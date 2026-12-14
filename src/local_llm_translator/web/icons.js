const shapes = {
  settings: '<path d="m10 3-.6 2.1-1.7.9-2.1-.6-2 3.5 1.5 1.6v2l-1.5 1.6 2 3.5 2.1-.6 1.7.9.6 2.1h4l.6-2.1 1.7-.9 2.1.6 2-3.5-1.5-1.6v-2l1.5-1.6-2-3.5-2.1.6-1.7-.9L14 3z"/><circle cx="12" cy="11.5" r="3"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
  moon: '<path d="M20.5 15.4A8.8 8.8 0 0 1 8.6 3.5 9 9 0 1 0 20.5 15.4Z"/>',
  more: '<circle cx="5" cy="12" r="1.2" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.2" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.2" fill="currentColor" stroke="none"/>',
  unity: '<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Zm0 9 8-4.5M12 12v9m0-9L4 7.5m4-2.2 8 4.5v9"/>',
  renpy: '<path d="M12 6c-2-2-5-2.5-8-2v13c3-.5 6 0 8 2 2-2 5-2.5 8-2V4c-3-.5-6 0-8 2Zm0 0v13M7 8c1-.1 1.8.2 2.5.6m5 .6c.7-.4 1.5-.7 2.5-.6"/>',
  games: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 9h18M7 13h4M9 11v4M16 13h.01M18 15h.01"/>',
  models: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 3v3m6-3v3M9 18v3m6-3v3M3 9h3m-3 6h3m12-6h3m-3 6h3"/><rect x="10" y="10" width="4" height="4" rx=".5"/>',
  assets: '<path d="m12 3 9 5-9 5-9-5 9-5ZM3 12l9 5 9-5M3 16l9 5 9-5"/>',
  library: '<path d="M4 19V5a2 2 0 0 1 2-2h6v16H6a2 2 0 1 0 0 4h6m0-20h6a2 2 0 0 1 2 2v14h-8m-5-12h2m6 0h2m-2 4h2"/>',
  logs: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6m-6 4h6m-6 4h4"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
  folderPlus: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Zm9 3v6m-3-3h6"/>',
  file: '<path d="M7 3h7l5 5v11a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Zm7 0v5h5m-9 3 5 3-5 3v-6Z"/>',
  path: '<path d="m10 13 4-4m-6 6-1 1a3 3 0 0 1-4-4l4-4a3 3 0 0 1 4 0m2 7a3 3 0 0 0 4 0l4-4a3 3 0 0 0-4-4l-1 1"/>',
  play: '<path d="M8 5v14l11-7-11-7Z"/>',
  refresh: '<path d="M20 7v5h-5M4 17v-5h5m-4.6-2a8 8 0 0 1 13-4L20 12M4 12l2.6 4A8 8 0 0 0 20 14"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  down: '<path d="m6 9 6 6 6-6"/>',
  download: '<path d="M12 3v12m-4-4 4 4 4-4M4 16v4h16v-4"/>',
  upload: '<path d="M12 16V4m-4 4 4-4 4 4M4 16v4h16v-4"/>',
  save: '<path d="M5 3h12l4 4v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Zm3 0v6h8V3M7 21v-8h10v8"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  left: '<path d="m15 6-6 6 6 6"/>',
  right: '<path d="m9 6 6 6-6 6"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
  eye: '<path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6-10-6-10-6Z"/><circle cx="12" cy="12" r="2"/>',
  hide: '<path d="m3 3 18 18M10.5 6.1 12 6c6.4 0 10 6 10 6a14 14 0 0 1-3.4 3.6M6.3 7.8A16 16 0 0 0 2 12s3.6 6 10 6c1.2 0 2.3-.2 3.3-.6"/>',
  pause: '<path d="M8 5v14M16 5v14"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
};

export function icon(name, size = 16) {
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${shapes[name]}</svg>`;
}
