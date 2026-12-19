"""Actual playback page controls against isolated HTTP audio fixtures."""
from pathlib import Path
import os
import subprocess
import pytest
from browser_env import needs_browser

@needs_browser
@pytest.mark.parametrize('format', ['wav', 'm4a', 'webm'])
def test_playback_failure_seek_and_persistence_in_real_browser(tmp_path, format):
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    if format in ('m4a', 'webm'):
        import av
        from hakoniwa.music_remux import mp4_info, webm_info
        fixture = tmp_path / ('draft-audio.webm' if format == 'webm' else 'draft-audio.mp4')
        options = {} if format == 'webm' else {'movflags': '+faststart'}
        with av.open(str(fixture), 'w', options=options) as dst:
            stream = dst.add_stream('libopus' if format == 'webm' else 'aac', rate=48000)
            stream.layout = 'mono'
            for second in range(300):
                frame = av.AudioFrame(format='s16', layout='mono', samples=48000)
                frame.sample_rate, frame.pts = 48000, second * 48000
                frame.planes[0].update(bytes(48000 * 2))
                for packet in stream.encode(frame):
                    dst.mux(packet)
            for packet in stream.encode(None):
                dst.mux(packet)
        if format == 'webm':
            codec, duration = webm_info(fixture.read_bytes())
            assert codec == 'A_OPUS' and 299000 <= duration <= 301000
        else:
            assert mp4_info(fixture.read_bytes()) == ('aac', 300000)
        env['HAKONIWA_TEST_AUDIO_FIXTURE'] = str(fixture)
    result = subprocess.run(["node", str(root / "tests/music_pending_seek_browser.mjs")],
                            cwd=root, env=env, capture_output=True, text=True, timeout=75)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('script', [
    'test_music_engine.mjs', 'test_music_pending_seek.mjs',
    'test_music_play_lifecycle.mjs', 'test_music_restore_order.mjs',
    'test_music_auto.mjs', 'test_music_auto_lifecycle.mjs',
    'test_music_queue_identity.mjs', 'test_music_radio_client.mjs', 'test_music_radio_lifecycle.mjs', 'test_music_radio_selection.mjs', 'test_music_radio_style.mjs',
])
def test_media_engine_invariants(script):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(['node', str(root / 'tests' / script)], cwd=root,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


@needs_browser
@pytest.mark.parametrize('script', ['music_radio_lifecycle_browser.mjs', 'music_radio_queue_browser.mjs', 'music_radio_selection_browser.mjs', 'music_radio_style_browser.mjs'])
def test_radio_results_respect_newer_playback_in_real_browser(tmp_path, script):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(['node', str(root/'tests'/script),
                             str(tmp_path/'radio-lifecycle.png')], cwd=root,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
