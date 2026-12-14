<template>
  <svg
    xmlns="http://www.w3.org/2000/svg"
    aria-hidden="true"
    style="position: absolute; width: 0; height: 0; overflow: hidden"
  >
    <symbol id="i-search" viewBox="0 0 24 24">
      <circle cx="11" cy="11" r="7" />
      <path d="M16.5 16.5 21 21" />
    </symbol>
    <symbol id="i-book" viewBox="0 0 24 24">
      <path
        d="M12 5.5C10.5 4 8 3.5 4 3.5v15c4 0 6.5.5 8 2 1.5-1.5 4-2 8-2v-15c-4 0-6.5.5-8 2z"
      />
      <path d="M12 5.5v15" />
    </symbol>
    <symbol id="i-users" viewBox="0 0 24 24">
      <circle cx="9" cy="8" r="3.5" />
      <path d="M2.5 20c0-3.6 2.9-6 6.5-6s6.5 2.4 6.5 6" />
      <circle cx="17.5" cy="9" r="2.5" />
      <path d="M16.5 14.2c2.9.3 5 2.4 5 5.3" />
    </symbol>
    <symbol id="i-sliders" viewBox="0 0 24 24">
      <path d="M4 7h16M4 12h16M4 17h16" />
      <circle cx="9" cy="7" r="2.2" />
      <circle cx="15" cy="12" r="2.2" />
      <circle cx="8" cy="17" r="2.2" />
    </symbol>
    <symbol id="i-pulse" viewBox="0 0 24 24">
      <path d="M3 12h4l3-8 4 16 3-8h4" />
    </symbol>
    <symbol id="i-clock" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3.5 2" />
    </symbol>
    <symbol id="i-chev-d" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6" /></symbol>
    <symbol id="i-chev-l" viewBox="0 0 24 24">
      <path d="m15 6-6 6 6 6" />
    </symbol>
    <symbol id="i-chev-r" viewBox="0 0 24 24"><path d="m9 6 6 6-6 6" /></symbol>
    <symbol id="i-plus" viewBox="0 0 24 24">
      <path d="M12 5v14M5 12h14" />
    </symbol>
    <symbol id="i-x" viewBox="0 0 24 24">
      <path d="M6 6l12 12M18 6 6 18" />
    </symbol>
    <symbol id="i-pencil" viewBox="0 0 24 24">
      <path d="M4 20h4L18.5 9.5a2.1 2.1 0 0 0-3-3L5 17z" />
      <path d="M13.5 8.5l3 3" />
    </symbol>
    <symbol id="i-download" viewBox="0 0 24 24">
      <path d="M12 4v11" />
      <path d="m7 11 5 4.5 5-4.5" />
      <path d="M5 20h14" />
    </symbol>
    <symbol id="i-eye" viewBox="0 0 24 24">
      <path d="M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6z" />
      <circle cx="12" cy="12" r="2.5" />
    </symbol>
    <symbol id="i-ext" viewBox="0 0 24 24">
      <path d="M14 4h6v6" />
      <path d="M20 4 11 13" />
      <path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />
    </symbol>
    <symbol id="i-max" viewBox="0 0 24 24">
      <path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5" />
    </symbol>
    <symbol id="i-min" viewBox="0 0 24 24">
      <path d="M9 4v5H4M20 9h-5V4M15 20v-5h5M4 15h5v5" />
    </symbol>
    <symbol id="i-check" viewBox="0 0 24 24">
      <path d="m5 12.5 4.5 4.5L19 7.5" />
    </symbol>
    <symbol id="i-alert" viewBox="0 0 24 24">
      <path d="M12 3.5 22 20H2z" />
      <path d="M12 9.5v5" />
      <path d="M12 17.2v.3" />
    </symbol>
    <symbol id="i-skip" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="9" />
      <path d="M8 12h8" />
    </symbol>
    <symbol id="i-half" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="9" />
      <path
        d="M12 3a9 9 0 0 1 0 18z"
        fill="currentColor"
        fill-opacity=".3"
        stroke="none"
      />
    </symbol>
    <symbol id="i-lock" viewBox="0 0 24 24">
      <rect x="5" y="11" width="14" height="9" rx="1.5" />
      <path d="M8 11V8a4 4 0 0 1 8 0v3" />
    </symbol>
    <symbol id="i-globe" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="9" />
      <path d="M3 12h18" />
      <path
        d="M12 3c2.5 2.5 3.5 5.5 3.5 9s-1 6.5-3.5 9c-2.5-2.5-3.5-5.5-3.5-9s1-6.5 3.5-9z"
      />
    </symbol>
    <symbol id="i-refresh" viewBox="0 0 24 24">
      <path d="M20 12a8 8 0 1 1-2.6-5.9" />
      <path d="M20 4v5h-5" />
    </symbol>
    <symbol id="i-trash" viewBox="0 0 24 24">
      <path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l1 13h9l1-13" />
      <path d="M10 11v5M14 11v5" />
    </symbol>
    <symbol id="i-user" viewBox="0 0 24 24">
      <circle cx="12" cy="8" r="3.5" />
      <path d="M5 20c0-3.6 3.1-6 7-6s7 2.4 7 6" />
    </symbol>
    <symbol id="i-logout" viewBox="0 0 24 24">
      <path d="M10 4H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h5" />
      <path d="M14 8l4 4-4 4M18 12H9" />
    </symbol>
    <symbol id="i-key" viewBox="0 0 24 24">
      <circle cx="8" cy="15" r="4" />
      <path d="M11 12l9-9M16 7l3 3M13.5 9.5l2.5 2.5" />
    </symbol>
    <symbol id="i-copy" viewBox="0 0 24 24">
      <rect x="9" y="9" width="11" height="11" rx="1.5" />
      <path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1" />
    </symbol>
    <symbol id="i-info" viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 11v5" />
      <path d="M12 8v.3" />
    </symbol>
    <symbol id="i-doc" viewBox="0 0 24 24">
      <path d="M6 3.5h8l4 4v13H6z" />
      <path d="M14 3.5v4h4" />
      <path d="M8.5 12h7M8.5 15.5h7" />
    </symbol>
    <symbol id="i-panel" viewBox="0 0 24 24">
      <rect x="3.5" y="5" width="17" height="14" rx="1.5" />
      <path d="M9.5 5v14" />
    </symbol>
    <symbol id="i-dash" viewBox="0 0 24 24"><path d="M6 12h12" /></symbol>
    <symbol id="i-list" viewBox="0 0 24 24">
      <path d="M9 6h11M9 12h11M9 18h11" />
      <path d="M4.5 6h.3M4.5 12h.3M4.5 18h.3" />
    </symbol>
    <symbol id="i-pal" viewBox="0 0 24 24">
      <path
        d="M12 3a9 9 0 1 0 0 18c1.6 0 2.2-1 1.6-2.2-.7-1.4.2-2.8 1.8-2.8H17a4 4 0 0 0 4-4c0-5-4-9-9-9z"
      />
      <circle cx="8" cy="9" r="1.1" fill="currentColor" stroke="none" />
      <circle cx="12" cy="7.5" r="1.1" fill="currentColor" stroke="none" />
      <circle cx="16" cy="9" r="1.1" fill="currentColor" stroke="none" />
    </symbol>
  </svg>
</template>
