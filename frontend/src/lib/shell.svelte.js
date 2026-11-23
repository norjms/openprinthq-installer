// The page's left rail is drawn by the layout; a screen that has something for it (the interview's stage
// list) hands it a snippet here. Only presentation passes through this: the data stays with the screen.

// managing: the hub is installed, so the page is the installation's settings rather than the installer.
/** @type {{ rail: import('svelte').Snippet | undefined, managing: boolean }} */
export const shell = $state({ rail: undefined, managing: false });

/**
 * The chip colour for a status the manager returns.
 * @param {string | undefined} status
 */
export function tone(status) {
  switch (status) {
    case 'passed':
    case 'done':
      return 'ok';
    case 'failed':
      return 'bad';
    case 'deferred':
    case 'warning':
      return 'warn';
    case 'running':
      return 'live';
    default:
      return '';
  }
}
