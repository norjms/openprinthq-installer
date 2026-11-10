// Whether this browser is signed in to the installer (V1-MGR-06). 'unknown' until the manager has said;
// 'out' shows the sign-in explanation instead of the screens. Any call answered AUTH_REQUIRED sets 'out'.

/** @type {{ status: 'unknown' | 'in' | 'out' }} */
export const session = $state({ status: 'unknown' });

// The host commands that make a new sign-in link, for the two images (docs/running-the-manager.md).
export const LINK_COMMANDS = [
  'docker exec artisanhub-manager python -m manager signin-link',
  'docker exec artisanhub-manager /app/artisanhub-manager signin-link',
];
