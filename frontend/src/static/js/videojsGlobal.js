import videojs from 'video.js';

globalThis.videojs = videojs;

// Load a minute ahead from the start, so a slow connection has time to recover.
// video.js has no player option for this, and it logs a warning when it is set.
videojs.Vhs.GOAL_BUFFER_LENGTH = 60;

export default videojs;
