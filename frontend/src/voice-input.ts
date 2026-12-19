// 主聊语音输入状态机（Phase 3 Track B）：
// 统一走箱庭自建多语 ASR（POST /api/chat/transcribe），绝不隐式降级到第三方浏览器语音识别。
// 严格执行提交意图与安全边界门禁：
// 1. 仅用户显式点击「完成录入」才上传转写；
// 2. 60 秒单调时钟上限、7MB 最终 Blob 体积上限、音轨已断（readyState==='ended' / onended）、取消、切后台、切页（pageActive=false）均严格零上传。

export type VoicePhase = 'idle' | 'acquiring' | 'recording' | 'transcribing';
export type SubmitIntent = 'none' | 'manual' | 'cancel' | 'timeout' | 'size_limit' | 'background' | 'track_ended';

export const VOICE_MAX_MS = 60_000;
export const VOICE_MAX_BYTES = 7 * 1024 * 1024;

function monoNow(): number {
  if (typeof performance !== 'undefined' && typeof performance.now === 'function') {
    return performance.now();
  }
  return Date.now();
}

export function supportsSelfHostedVoice(): boolean {
  if (typeof window === 'undefined' || typeof navigator === 'undefined') return false;
  return typeof navigator.mediaDevices?.getUserMedia === 'function' && typeof window.MediaRecorder === 'function';
}

export function formatRecElapsed(ms: number): string {
  const sec = Math.max(0, Math.min(60, Math.floor(ms / 1000)));
  const mm = String(Math.floor(sec / 60)).padStart(2, '0');
  const ss = String(sec % 60).padStart(2, '0');
  return `${mm}:${ss}`;
}

export function pickAudioMimeType(): string {
  if (typeof window === 'undefined' || typeof window.MediaRecorder !== 'function') return '';
  const candidates = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm'];
  return candidates.find((t) => {
    try {
      return typeof window.MediaRecorder.isTypeSupported === 'function' && window.MediaRecorder.isTypeSupported(t);
    } catch {
      return false;
    }
  }) || '';
}

export type VoiceInputCallbacks = {
  onPhase: (phase: VoicePhase, elapsedMs: number) => void;
  onDictate: (text: string) => void;
  onNotice: (message: string, kind?: string) => void;
  isPageActive: () => boolean;
};

export class VoiceInputSession {
  private cb: VoiceInputCallbacks;
  private phase: VoicePhase = 'idle';
  private seq = 0;
  private disposed = false;
  private stream: MediaStream | null = null;
  private recorder: MediaRecorder | null = null;
  private limitTimer: number | null = null;
  private tickTimer: number | null = null;
  private startedMono = 0;
  private capturedBytes = 0;
  private trackEndedSeen = false;
  private transcribeAbort: AbortController | null = null;
  private intent: SubmitIntent = 'none';

  constructor(cb: VoiceInputCallbacks) {
    this.cb = cb;
  }

  private setPhase(phase: VoicePhase, elapsedMs = 0) {
    this.phase = phase;
    if (!this.disposed) this.cb.onPhase(phase, elapsedMs);
  }

  private clearTimers() {
    if (this.limitTimer != null) { window.clearTimeout(this.limitTimer); this.limitTimer = null; }
    if (this.tickTimer != null) { window.clearInterval(this.tickTimer); this.tickTimer = null; }
  }

  private stopStream(stream: MediaStream | null) {
    if (!stream) return;
    for (const track of stream.getTracks()) {
      try { track.onended = null; track.stop(); } catch { /* ignore */ }
    }
  }

  private releaseActiveMic() {
    this.clearTimers();
    this.stopStream(this.stream);
    this.stream = null;
    this.recorder = null;
  }

  private hasEndedTrack(stream: MediaStream | null): boolean {
    if (!stream) return false;
    try {
      return stream.getTracks().some((t) => t.readyState === 'ended');
    } catch {
      return false;
    }
  }

  get currentPhase(): VoicePhase {
    return this.phase;
  }

  /** 显式开始录音或显式点击完成提交。 */
  async toggle(): Promise<void> {
    if (this.disposed) return;
    if (this.phase === 'recording') {
      this.finishAndTranscribe();
      return;
    }
    if (this.phase === 'acquiring' || this.phase === 'transcribing') {
      return;
    }
    await this.start();
  }

  private async start(): Promise<void> {
    if (!supportsSelfHostedVoice()) {
      this.cb.onNotice('当前浏览器暂不支持录音输入', 'error');
      return;
    }
    if (typeof document !== 'undefined' && document.hidden) return;
    if (!this.cb.isPageActive()) return;

    const mySeq = ++this.seq;
    this.intent = 'none';
    this.capturedBytes = 0;
    this.trackEndedSeen = false;
    this.setPhase('acquiring', 0);

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
      // B1 门禁：等待麦克风授权期间若切后台、切页、卸载或取消，立即停轨且绝不进入录音态
      if (this.disposed || mySeq !== this.seq || (typeof document !== 'undefined' && document.hidden) || !this.cb.isPageActive()) {
        this.stopStream(stream);
        if (mySeq === this.seq) this.setPhase('idle', 0);
        return;
      }

      this.stream = stream;
      const mimeType = pickAudioMimeType();
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
      this.recorder = recorder;
      const chunks: Blob[] = [];
      let bytes = 0;
      let sessionTrackEnded = false;

      for (const track of stream.getTracks()) {
        track.onended = () => {
          sessionTrackEnded = true;
          if (this.disposed || mySeq !== this.seq) return;
          this.trackEndedSeen = true;
          if (this.phase === 'recording' && this.intent === 'none') {
            this.abort('track_ended', '麦克风已断开，录音已停止（未转写）');
          }
        };
      }

      recorder.ondataavailable = (ev: BlobEvent) => {
        if (mySeq !== this.seq) return;
        if (ev.data && ev.data.size > 0) {
          chunks.push(ev.data);
          bytes += ev.data.size;
          this.capturedBytes = bytes;
        }
        if (bytes >= VOICE_MAX_BYTES) {
          if (recorder.state === 'recording' && this.intent === 'none') {
            this.abort('size_limit', '录音已达 7MB 上限，已停止（未转写），请分段录制');
          }
        }
      };

      recorder.onerror = () => {
        this.stopStream(stream);
        if (mySeq !== this.seq) return;
        ++this.seq;
        this.releaseActiveMic();
        this.setPhase('idle', 0);
        this.cb.onNotice('录音出现异常，请重新说', 'error');
      };

      recorder.onstop = async () => {
        const trackDeadBeforeStop = sessionTrackEnded || this.trackEndedSeen || this.hasEndedTrack(stream);
        this.stopStream(stream);
        // 过期会话的 onstop 绝不修改当前会话状态
        if (this.disposed || mySeq !== this.seq) {
          chunks.length = 0;
          return;
        }
        const intent = this.intent;
        const elapsed = monoNow() - this.startedMono;
        this.releaseActiveMic();

        if (intent !== 'manual' || (typeof document !== 'undefined' && document.hidden) || !this.cb.isPageActive()) {
          chunks.length = 0;
          this.setPhase('idle', 0);
          return;
        }
        if (trackDeadBeforeStop) {
          chunks.length = 0;
          this.setPhase('idle', 0);
          this.cb.onNotice('麦克风已断开，录音已停止（未转写）');
          return;
        }
        if (elapsed >= VOICE_MAX_MS) {
          chunks.length = 0;
          this.setPhase('idle', 0);
          this.cb.onNotice('已达 60 秒上限，录音已停止（未转写），请重新录制');
          return;
        }

        const outType = recorder.mimeType || mimeType || 'audio/webm';
        const ext = outType.includes('mp4') ? 'm4a' : 'webm';
        const blob = new Blob(chunks, { type: outType });
        chunks.length = 0;
        const finalBytes = Math.max(bytes, typeof blob.size === 'number' ? blob.size : 0);

        if (finalBytes >= VOICE_MAX_BYTES) {
          this.setPhase('idle', 0);
          this.cb.onNotice('录音已达 7MB 上限，已停止（未转写），请分段录制');
          return;
        }
        if (finalBytes <= 0) {
          this.setPhase('idle', 0);
          this.cb.onNotice('没有录到声音，可以再点一下说');
          return;
        }

        const ac = new AbortController();
        this.transcribeAbort = ac;
        this.setPhase('transcribing', 0);
        try {
          const resp = await fetch(`/api/chat/transcribe?name=ask-dictate.${ext}`, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': outType },
            body: blob,
            signal: ac.signal,
          });
          const data = await resp.json().catch(() => ({} as Record<string, unknown>));
          if (this.disposed || mySeq !== this.seq || (typeof document !== 'undefined' && document.hidden) || !this.cb.isPageActive()) {
            return;
          }
          if (!resp.ok) {
            const msg = typeof data.error === 'string' && data.error ? data.error
              : typeof data.detail === 'string' && data.detail ? data.detail
                : resp.status === 403 ? '当前是只读模式，不能使用语音转写'
                  : resp.status === 413 ? '语音片段过大，请缩短后再试'
                    : `语音转写失败（HTTP ${resp.status}）`;
            this.cb.onNotice(msg, 'error');
            return;
          }
          const text = typeof data.text === 'string' ? data.text.trim() : '';
          if (!text) {
            this.cb.onNotice('没有识别到清晰语音，可以再说一次');
            return;
          }
          this.cb.onDictate(text);
        } catch (err: any) {
          if (err?.name === 'AbortError' || this.disposed || mySeq !== this.seq) return;
          this.cb.onNotice('语音转写连接失败，请稍后重试', 'error');
        } finally {
          if (this.transcribeAbort === ac) this.transcribeAbort = null;
          if (mySeq === this.seq) this.setPhase('idle', 0);
        }
      };

      this.startedMono = monoNow();
      recorder.start(1000);
      this.setPhase('recording', 0);
      this.tickTimer = window.setInterval(() => {
        if (this.disposed || mySeq !== this.seq || this.phase !== 'recording') return;
        const elapsed = monoNow() - this.startedMono;
        if (elapsed >= VOICE_MAX_MS) {
          this.abort('timeout', '已达 60 秒上限，录音已停止（未转写），请重新录制');
          return;
        }
        this.setPhase('recording', elapsed);
      }, 250);
      this.limitTimer = window.setTimeout(() => {
        if (this.disposed || mySeq !== this.seq || this.phase !== 'recording') return;
        this.abort('timeout', '已达 60 秒上限，录音已停止（未转写），请重新录制');
      }, VOICE_MAX_MS);
    } catch (err: any) {
      if (mySeq !== this.seq) return;
      this.releaseActiveMic();
      this.setPhase('idle', 0);
      const denied = err?.name === 'NotAllowedError' || err?.name === 'PermissionDeniedError';
      this.cb.onNotice(denied ? '未获得麦克风权限，仍可直接打字' : '麦克风打开失败，请重试', 'error');
    }
  }

  /** 仅用户显式点击完成按钮时调用：先校验单调时钟、音轨与体积边界，全部通过才标记 manual 意图并停录。 */
  finishAndTranscribe(): void {
    if (this.disposed || this.phase !== 'recording' || !this.recorder) return;
    if (this.trackEndedSeen || this.hasEndedTrack(this.stream)) {
      this.abort('track_ended', '麦克风已断开，录音已停止（未转写）');
      return;
    }
    if (monoNow() - this.startedMono >= VOICE_MAX_MS) {
      this.abort('timeout', '已达 60 秒上限，录音已停止（未转写），请重新录制');
      return;
    }
    if (this.capturedBytes >= VOICE_MAX_BYTES) {
      this.abort('size_limit', '录音已达 7MB 上限，已停止（未转写），请分段录制');
      return;
    }
    if (this.recorder.state !== 'recording') {
      this.abort('cancel', '录音已中断，请重新录制');
      return;
    }
    this.intent = 'manual';
    this.clearTimers();
    this.setPhase('transcribing', 0);
    try {
      this.recorder.stop();
    } catch {
      this.abort('cancel', '录音结束异常，请重试');
    }
  }

  /** 取消录音或中断进行中的转写，绝不提交。 */
  abort(reason: Exclude<SubmitIntent, 'none' | 'manual'>, notice?: string): void {
    const wasActive = this.phase !== 'idle';
    this.intent = reason;
    ++this.seq;
    this.transcribeAbort?.abort();
    this.transcribeAbort = null;
    const rec = this.recorder;
    this.clearTimers();
    if (rec && rec.state === 'recording') {
      try { rec.stop(); } catch { /* ignore */ }
    }
    this.releaseActiveMic();
    this.setPhase('idle', 0);
    if (wasActive && notice && !this.disposed) {
      this.cb.onNotice(notice);
    }
  }

  dispose(): void {
    this.disposed = true;
    this.abort('background');
  }
}
