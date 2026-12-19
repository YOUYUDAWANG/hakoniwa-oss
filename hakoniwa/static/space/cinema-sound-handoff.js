// Browser playback follows the last explicit choice, not the order of media events.
export function createCinemaSoundHandoff({ music, pauseFilm }) {
  let pausedByCinema = null;
  let filmIntent = null;

  function pauseMusic(includeLoading = false) {
    const { status } = music.meta();
    if (status !== 'playing' && !(includeLoading && status === 'loading')) return;
    const load = music.loadVersion();
    void music.command('pause');
    pausedByCinema = { load, control: music.controlVersion() };
    filmIntent = pausedByCinema.control;
  }

  return {
    filmRequested() { filmIntent = music.controlVersion(); },
    nativeStarted() { pauseMusic(); },
    webStarted() {
      if (filmIntent === music.controlVersion()) pauseMusic(true);
      else if (['playing', 'loading'].includes(music.meta().status)) {
        pausedByCinema = null;
        pauseFilm();
      }
    },
    close() {
      const paused = pausedByCinema;
      pausedByCinema = null;
      filmIntent = null;
      if (paused && music.meta().status === 'paused'
        && music.loadVersion() === paused.load && music.controlVersion() === paused.control) {
        void music.command('resume');
      }
    },
  };
}
