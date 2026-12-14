const { app } = require('electron');

import('./main.mjs').catch((error) => {
  process.stderr.write(`ChatGPT bridge failed to start: ${error instanceof Error ? error.stack : String(error)}\n`);
  app.quit();
});
