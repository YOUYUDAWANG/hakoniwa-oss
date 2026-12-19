"""Session-bound commands; browser reports actual outcome, never inferred success."""
import json
import math
import re
from datetime import datetime

from . import clock, domain_registry

ACTIONS = {'pause', 'resume', 'next', 'previous', 'seek', 'volume', 'play', 'enqueue', 'play_next', 'open'}
PICK_POSITIONS = ('next', 'tail')
_SONG_ID = re.compile(r'^(?:[\w.-]{1,96}|online:[a-z0-9_-]{2,24}:[A-Za-z0-9_\-.|=]{1,120})$')
_PENDING_RUN = """(run_id IS NULL OR EXISTS(SELECT 1 FROM butler_runs r WHERE r.id=run_id
    AND r.status NOT IN ('cancelled','failed') AND NOT r.cancel_requested))"""

def session_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9-]{36}', value):
        raise ValueError('音乐会话无效')
    return value

def _merge_pending_picks(existing: list[dict], incoming: list[dict], *, position: str) -> list[dict]:
    """连续两次推歌尚未送达时合并去重，不静默覆盖前一批。"""
    ordered = (incoming + existing) if position == 'next' else (existing + incoming)
    merged, seen = [], set()
    for s in ordered:
        sid = s.get('id') if isinstance(s, dict) else None
        if not sid or sid in seen:
            continue
        seen.add(sid)
        merged.append(s)
    return merged


async def _upsert_append_picks(conn, sid: str, revision: int, songs: list[dict], *, position: str) -> int:
    prev = await conn.fetch(
        """SELECT id, args FROM music_commands
           WHERE session_id=$1 AND status='pending' AND run_id IS NULL AND action='append_picks'
           ORDER BY id""",
        sid,
    )
    existing: list[dict] = []
    for row in prev:
        raw_args = row['args']
        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args)
            except ValueError:
                raw_args = {}
        if isinstance(raw_args, dict) and isinstance(raw_args.get('songs'), list):
            existing.extend(raw_args['songs'])
    if prev:
        await conn.execute(
            """UPDATE music_commands SET status='superseded', finished_at=now()
               WHERE session_id=$1 AND status='pending' AND run_id IS NULL AND action='append_picks'""",
            sid,
        )
    merged = _merge_pending_picks(existing, songs, position=position)
    args = {'songs': merged, 'next': position == 'next'}
    cid = await conn.fetchval(
        """INSERT INTO music_commands(session_id, run_id, action, args, expected_revision)
           VALUES ($1, NULL, 'append_picks', $2, $3) RETURNING id""",
        sid, args, revision,
    )
    return int(cid)


async def heartbeat(conn, sid, owner, snapshot, enabled):
    session_id(sid)
    if not isinstance(snapshot, dict):
        raise ValueError('播放状态无效')
    revision = snapshot.get('revision')
    if type(revision) is not int or revision < 0:
        raise ValueError('播放状态版本无效')
    # Only bounded playback metadata; no credentials, full queue or audio URLs.
    clean = {k: snapshot.get(k) for k in ('revision','status','position','duration','volume','repeat')}
    song = snapshot.get('song')
    clean['song'] = (
        {k: str(song.get(k) or '')[:300] for k in ('id', 'title', 'artist', 'album')}
        | ({'by': 'nijika'} if song.get('by') == 'nijika' else {})
        | ({'why': str(song.get('why') or '')[:120]} if song.get('why') else {})
    ) if isinstance(song, dict) else None
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(hashtext($1))',sid)
        r = await conn.fetchrow('SELECT owner FROM music_sessions WHERE id=$1 FOR UPDATE', sid)
        if r and r['owner'] != owner:
            raise ValueError('音乐会话不属于当前用户')
        if r:
            previous=await conn.fetchval('SELECT revision FROM music_sessions WHERE id=$1',sid)
            if revision<previous: return []
        await conn.execute('''INSERT INTO music_sessions(id,owner,revision,enabled,snapshot) VALUES($1,$2,$3,$4,$5)
            ON CONFLICT(id) DO UPDATE SET revision=EXCLUDED.revision, enabled=EXCLUDED.enabled,
            snapshot=EXCLUDED.snapshot,updated_at=now()''',sid,owner,revision,bool(enabled),clean)
        # 页面刚因 miss 打开：把短时寄存的听歌操纵/排歌落成待执行指令（ref）
        if enabled:
            park_bridge = domain_registry.get_control_park()
            intent = park_bridge.claim_fn(owner=owner, surface='music') if park_bridge else None
            if not intent and park_bridge and isinstance(owner, str) and owner.startswith('owner:'):
                intent = park_bridge.claim_fn(owner='owner', surface='music')
            if intent and intent['action'] in (ACTIONS | {'append_picks'}):
                if intent['action'] == 'append_picks':
                    park_args = intent.get('args') or {}
                    park_songs = park_args.get('songs') if isinstance(park_args.get('songs'), list) else []
                    if park_songs:
                        pos = 'next' if park_args.get('next', True) else 'tail'
                        await _upsert_append_picks(conn, sid, revision, park_songs, position=pos)
                else:
                    await conn.execute("""INSERT INTO music_commands(session_id, run_id, action, args, expected_revision)
                        VALUES ($1, NULL, $2, $3, $4)""",
                        sid, intent['action'], intent.get('args') or {}, revision)
        # 显式下发指令（run_id IS NULL，含 push_control 与 append_picks）不再因心跳版本号微动自毁，放宽至 60s TTL；
        # 仅用户关闭控制、超时或关联轮次取消时作废。
        await conn.execute("""UPDATE music_commands SET status='superseded', finished_at=now()
            WHERE session_id=$1 AND status='pending' AND (
                (run_id IS NOT NULL AND expected_revision<>$2)
                OR NOT $3 OR created_at<now()-interval '60 seconds'
                OR EXISTS(SELECT 1 FROM butler_runs r WHERE r.id=run_id AND (r.cancel_requested OR r.status IN ('cancelled','failed'))))""",sid,revision,bool(enabled))
        # 按 id 顺序逐条送出待执行指令
        rows = await conn.fetch(f"""SELECT id,action,args,expected_revision FROM music_commands
            WHERE session_id=$1 AND status='pending' AND {_PENDING_RUN}
            ORDER BY id LIMIT 1""",sid)
    return [dict(r) for r in rows]

async def enqueue(conn, sid, run_id, action, args, expected_revision):
    if action not in ACTIONS:
        raise ValueError('不支持的音乐操作')
    async with conn.transaction():
        r=await conn.fetchrow("SELECT *,updated_at>now()-interval '30 seconds' AS fresh FROM music_sessions WHERE id=$1 FOR UPDATE",sid)
        if not r or not r['fresh'] or not r['enabled']:
            raise ValueError('当前音乐页面未连接或已停止Agent控制')
        if r['revision'] != expected_revision:
            raise ValueError('用户已改变播放状态，本轮旧指令已失效')
        cid=await conn.fetchval('''INSERT INTO music_commands(session_id,run_id,action,args,expected_revision)
            VALUES($1,$2,$3,$4,$5) ON CONFLICT(session_id,run_id,expected_revision) DO NOTHING RETURNING id''',sid,run_id,action,args,expected_revision)
        if cid is None:
            raise ValueError('本轮已提交过操作，请先查询执行结果')
    return cid

def player_song(song):
    """播放器队列只收编号、歌名和封面这几项。编号对不上前端就整首丢掉。"""
    if not isinstance(song, dict):
        return None
    sid = song.get('id')
    if not isinstance(sid, str) or not _SONG_ID.fullmatch(sid) or '..' in sid:
        return None
    out = {'id': sid}
    for k in ('title', 'artist', 'album', 'albumId', 'coverArt', 'provider', 'sourceLabel'):
        v = song.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v.strip()[:300]
    why = song.get('why')
    if isinstance(why, str) and why.strip():
        out['why'] = why.strip()[:200]
    dur = song.get('duration')
    if type(dur) in (int, float) and dur >= 0:
        out['duration'] = dur
    if song.get('starred') is True:
        out['starred'] = True
    if song.get('online') is True or sid.startswith('online:'):
        out['online'] = True
    # 这一首是她哪一批推给他的：网页放完报上来时带回来，推荐才知道自己推得准不准
    for k, top in (('recBatch', 64), ('recSurface', 24)):
        v = song.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v.strip()[:top]
    return out


def _publish_music_miss(*, action: str, reason: str) -> None:
    """听歌没连上 / 关了动手 / 没在放：让开着的 #/space 立刻看见（ref / ref）。"""
    from .streams import publish_space_event

    if reason in ('no_session', 'no_playback'):
        # reason=control_miss：只切页，不另弹「她带你来了」（miss 自己会粘住）（ref）
        publish_space_event(
            'space_action',
            {'op': 'navigate', 'posture': 'music', 'reason': 'control_miss'},
        )
    publish_space_event(
        'space_control_miss',
        {'surface': 'music', 'action': action, 'reason': reason, 'label': '听歌'},
    )


async def push_picks(conn, songs, *, position='next', owner=None):
    """把挑好的歌写成一条播放器命令，交给下一次心跳。

    position='next'（默认）：插在正在放的那首紧后面，下一首就是这批的第一首。
    position='tail'：加到队尾，排在已经排好的歌后面。
    只打到 15 秒内还在报状态、并且开着「让虹夏排歌」的会话。没有这样的会话就不写命令。
    同一事务里先作废还没送达的上一批，再写入这一批，避免两批一起抢「下一首」。
    没命中时不再静默：打开听歌并广播 space_control_miss，成功时立刻广播 music_picks 粘住。
    """
    if position not in PICK_POSITIONS:
        raise ValueError('position 只能是 next 或 tail')
    clean, seen = [], set()
    for song in songs or []:
        one = player_song(song)
        if not one or one['id'] in seen:
            continue
        seen.add(one['id'])
        clean.append(one)
    base = {'queued': False, 'position': position, 'session': None, 'command': None, 'song_ids': []}
    if not clean:
        return base | {'note': '没有能排进播放器的歌'}
    async with conn.transaction():
        # 先找活着的会话（含关了动手的），好区分「没开页」「关了动手」
        if owner:
            row = await conn.fetchrow("""SELECT id, revision, enabled, snapshot FROM music_sessions
                WHERE (owner=$1 OR ($1='owner' AND owner LIKE 'owner:%'))
                  AND updated_at > now() - interval '30 seconds'
                ORDER BY enabled DESC, updated_at DESC LIMIT 1 FOR UPDATE""", owner)
        else:
            row = await conn.fetchrow("""SELECT id, revision, enabled, snapshot FROM music_sessions
                WHERE updated_at > now() - interval '30 seconds'
                ORDER BY enabled DESC, updated_at DESC LIMIT 1 FOR UPDATE""")
        if not row:
            try:
                _publish_music_miss(action='append_picks', reason='no_session')
            except Exception:
                pass
            args_park = {'songs': clean, 'next': position == 'next'}
            park_bridge = domain_registry.get_control_park() if owner else None
            if park_bridge:
                park_bridge.park_fn(owner=owner, surface='music', action='append_picks', args=args_park)
            return base | {
                'note': '播放器没连上：已请打开听歌，连上后会自动排进',
                'opened': True,
                'parked': bool(park_bridge),
            }
        if not row['enabled']:
            try:
                _publish_music_miss(action='append_picks', reason='disabled')
            except Exception:
                pass
            return base | {
                'session': row['id'],
                'note': '他关了「让她动手」，这批还没排进去',
            }
        sid = row['id']
        cid = await _upsert_append_picks(conn, sid, row['revision'], clean, position=position)
    where = '会插在当前这首后面，下一首就是这批的第一首' if position == 'next' else '加在队列最后，排在已经排好的歌后面'
    try:
        from .streams import publish_space_event
        publish_space_event(
            'music_picks',
            {
                'count': len(clean),
                'position': position,
                'song_ids': [s['id'] for s in clean],
            },
        )
    except Exception:
        pass
    return {'queued': True, 'position': position, 'session': sid, 'command': int(cid),
            'song_ids': [s['id'] for s in clean],
            'note': f'已发给播放器，{where}。播放器下一次心跳就会更新「接下来」，还没收到回执'}


async def push_control(conn, action, args=None, *, owner=None):
    """WSL 虹夏立刻控播放器：找 15 秒内还在报、且开着控制的会话，写入一条运输命令。

    与 push_picks 一样不绑 butler run_id。无会话或关了「让她动手」时 queued=false，不装成功。
    """
    if action not in ACTIONS:
        raise ValueError(f'不支持的音乐操作：{action}')
    clean_args = dict(args or {})
    base = {'queued': False, 'session': None, 'command': None, 'action': action}
    async with conn.transaction():
        if owner:
            row = await conn.fetchrow("""SELECT id, revision, enabled, snapshot FROM music_sessions
                WHERE (owner=$1 OR ($1='owner' AND owner LIKE 'owner:%'))
                  AND updated_at > now() - interval '30 seconds'
                ORDER BY enabled DESC, updated_at DESC LIMIT 1 FOR UPDATE""", owner)
        else:
            row = await conn.fetchrow("""SELECT id, revision, enabled, snapshot FROM music_sessions
                WHERE updated_at > now() - interval '30 seconds'
                ORDER BY enabled DESC, updated_at DESC LIMIT 1 FOR UPDATE""")
        if not row:
            # 没心跳：请开着的 #/space 切到听歌；指令短时寄存，连上后自动送出（ref / ref）
            try:
                _publish_music_miss(action=action, reason='no_session')
            except Exception:
                pass
            park_bridge = domain_registry.get_control_park() if owner else None
            if park_bridge:
                park_bridge.park_fn(owner=owner, surface='music', action=action, args=clean_args)
            return base | {
                'note': '播放器没连上：已请打开听歌，连上后会自动送出这条操纵',
                'opened': True,
                'parked': bool(park_bridge),
            }
        if not row['enabled']:
            try:
                _publish_music_miss(action=action, reason='disabled')
            except Exception:
                pass
            return base | {'session': row['id'], 'note': '他关了「让她动手」，这条没发出去'}
        cid = await conn.fetchval(
            """INSERT INTO music_commands(session_id, run_id, action, args, expected_revision)
               VALUES ($1, NULL, $2, $3, $4) RETURNING id""",
            row['id'], action, clean_args, row['revision'],
        )
    return {
        'queued': True, 'session': row['id'], 'command': int(cid), 'action': action,
        'note': '已发给播放器，下一次心跳就会执行；还没收到回执，不能声称已经停/切了',
    }


async def acknowledge(conn,sid,owner,cid,result):
    if result.get('status') not in ('applied','failed','superseded'):
        raise ValueError('执行回执无效')
    clean={k:result.get(k) for k in ('status','playback_status','revision','reason')}
    n=await conn.execute('''UPDATE music_commands SET status=$4,result=$5,finished_at=now()
        WHERE id=$3 AND session_id=$1 AND status='pending'
        AND EXISTS(SELECT 1 FROM music_sessions WHERE id=$1 AND owner=$2)''',sid,owner,cid,clean['status'],clean)
    return n=='UPDATE 1'


HANDOFF_KEY = 'music.handoff'


def _clean_seconds(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return 0.0
    f = float(value)
    if not math.isfinite(f) or f < 0:
        return 0.0
    return round(f, 3)


def _clean_handoff(payload, *, tz: str | None = None) -> dict:
    if not isinstance(payload, dict):
        raise ValueError('播放接力数据无效')
    raw_device = payload.get('device')
    device = str(raw_device).strip()[:32] if isinstance(raw_device, str) and raw_device.strip() else 'desktop'
    clean_song = player_song(payload.get('song'))
    raw_queue = payload.get('queue')
    raw_idx = payload.get('queue_index')
    if isinstance(raw_idx, bool) or not isinstance(raw_idx, int):
        try:
            raw_idx = int(raw_idx)
        except (TypeError, ValueError):
            raw_idx = 0

    cleaned_queue: list[dict] = []
    mapped_idx: int | None = None
    if isinstance(raw_queue, list):
        for i, item in enumerate(raw_queue):
            s = player_song(item)
            if s is None:
                continue
            if i == raw_idx:
                mapped_idx = len(cleaned_queue)
            cleaned_queue.append(s)

    if cleaned_queue:
        if clean_song is not None and (mapped_idx is None or cleaned_queue[mapped_idx]['id'] != clean_song['id']):
            aligned_idx = next((idx_cand for idx_cand, q_item in enumerate(cleaned_queue) if q_item['id'] == clean_song['id']), None)
            if aligned_idx is not None:
                mapped_idx = aligned_idx
            else:
                cleaned_queue.append(clean_song)
                mapped_idx = len(cleaned_queue) - 1
        elif mapped_idx is None:
            mapped_idx = max(0, min(raw_idx, len(cleaned_queue) - 1))
        queue_index = mapped_idx
        if clean_song is None and 0 <= queue_index < len(cleaned_queue):
            clean_song = cleaned_queue[queue_index]
    else:
        queue_index = 0

    position = _clean_seconds(payload.get('position'))
    duration = _clean_seconds(payload.get('duration'))
    if duration <= 0.0 and isinstance(clean_song, dict) and isinstance(clean_song.get('duration'), (int, float)):
        duration = _clean_seconds(clean_song.get('duration'))
    status = 'playing' if payload.get('status') == 'playing' else 'paused'
    repeat_raw = payload.get('repeat')
    repeat = repeat_raw if repeat_raw in ('off', 'all', 'one') else 'off'

    return {
        'device': device,
        'song': clean_song,
        'queue': cleaned_queue,
        'queue_index': queue_index,
        'position': position,
        'duration': duration,
        'status': status,
        'repeat': repeat,
        'updated_at': clock.now(tz).isoformat(),
    }


async def get_handoff(conn) -> dict | None:
    raw = await conn.fetchval('SELECT value FROM settings WHERE key = $1', HANDOFF_KEY)
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _should_ignore_idle_handoff_overwrite(existing: dict | None, incoming: dict, *, now_dt) -> bool:
    """防止未播过歌的标签页/冷启动残留（paused 且 0:00）跨设备覆盖另一台设备真实听到的进度。"""
    if not isinstance(existing, dict) or not existing.get('song'):
        return False
    if incoming.get('status') != 'paused' or float(incoming.get('position') or 0) > 0.5:
        return False
    if str(incoming.get('device') or '') == str(existing.get('device') or ''):
        return False
    existing_has_progress = existing.get('status') == 'playing' or float(existing.get('position') or 0) > 1.0
    if not existing_has_progress:
        return False
    raw_ts = str(existing.get('updated_at') or '')
    if raw_ts:
        try:
            prev_dt = datetime.fromisoformat(raw_ts)
            if (now_dt - prev_dt).total_seconds() > 12 * 3600:
                return False
        except ValueError:
            pass
    return True


async def save_handoff(conn, payload, *, actor: str, tz: str | None = None) -> dict:
    doc = _clean_handoff(payload, tz=tz)
    existing = await get_handoff(conn)
    if _should_ignore_idle_handoff_overwrite(existing, doc, now_dt=clock.now(tz)):
        return existing  # type: ignore[return-value]
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by)
           VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE
           SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
        HANDOFF_KEY,
        json.dumps(doc, ensure_ascii=False),
        str(actor or 'owner')[:80],
    )
    if isinstance(payload, dict) and payload.get('pause_others') is True:
        caller_sid = str(payload.get('session_id') or '').strip()
        if caller_sid:
            try:
                others = await conn.fetch(
                    """SELECT id, revision FROM music_sessions
                       WHERE (owner = $1
                              OR ($1 = 'owner' AND owner LIKE 'owner:%')
                              OR ($1 LIKE 'owner:%' AND (owner = 'owner' OR owner LIKE 'owner:%')))
                         AND id <> $2 AND enabled = true
                         AND updated_at > now() - interval '60 seconds'""",
                    str(actor or 'owner'),
                    caller_sid,
                )
                for row in others:
                    await conn.execute(
                        """INSERT INTO music_commands(session_id, run_id, action, args, expected_revision)
                           VALUES ($1, NULL, 'pause', '{}'::jsonb, $2)""",
                        row['id'],
                        row['revision'],
                    )
            except Exception:
                pass
    return doc
