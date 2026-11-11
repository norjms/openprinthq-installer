<script>
  // Inline stroke icons. Always decorative: the text next to each says what it means.
  /** @type {{ name: 'check' | 'warning' | 'alert' | 'back' | 'restore' | 'dot' | 'copy' | 'signout', size?: number }} */
  let { name, size = 16 } = $props();
</script>

<svg
  aria-hidden="true"
  focusable="false"
  width={size}
  height={size}
  viewBox="0 0 24 24"
  fill="none"
  stroke="currentColor"
  stroke-width={name === 'check' ? 2.4 : 1.7}
  stroke-linecap="round"
  stroke-linejoin="round"
>
  {#if name === 'check'}
    <path d="M5 12l5 5L20 7" />
  {:else if name === 'warning'}
    <path
      d="M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"
    />
  {:else if name === 'alert'}
    <circle cx="12" cy="12" r="9" />
    <path d="M12 7.5v5.5M12 16.5h.01" />
  {:else if name === 'back'}
    <path d="M15 18l-6-6 6-6" />
  {:else if name === 'restore'}
    <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
    <path d="M3 3v5h5" />
  {:else if name === 'copy'}
    <rect x="9" y="9" width="11" height="11" rx="2" />
    <path d="M5 15V6a2 2 0 0 1 2-2h9" />
  {:else if name === 'signout'}
    <path d="M10 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h4" />
    <path d="M15 16l4-4-4-4M19 12H9" />
  {:else if name === 'dot'}
    <circle cx="12" cy="12" r="4" fill="currentColor" stroke="none" />
  {/if}
</svg>
