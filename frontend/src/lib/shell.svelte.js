// The page's left rail is drawn by the layout; a screen that has something for it (the interview's stage
// list) hands it a snippet here. Only presentation passes through this: the data stays with the screen.

/** @type {{ rail: import('svelte').Snippet | undefined }} */
export const shell = $state({ rail: undefined });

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
