import { Markup } from './html.ts';
// Core symbols from sopilot-final, complemented by contract-specific 24px outlines.
const shapes = {
  'book': '<path d="M12 5c-3-2-6-2-9-1v15c3-1 6-1 9 1 3-2 6-2 9-1V4c-3-1-6-1-9 1Zm0 0v15"/>',
  'chat': '<path d="M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-6 3V6a2 2 0 0 1 2-2Z"/><path d="M7 9h10M7 13h6"/>',
  'folder': '<path d="M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
  'check-circle': '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
  'file': '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9Z"/><path d="M14 3v6h6M8 13h8M8 17h5"/>',
  'chevron': '<path d="m9 5 7 7-7 7"/>',
  'down': '<path d="m6 9 6 6 6-6"/>',
  'search': '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  'arrow': '<path d="M5 12h14m-6-6 6 6-6 6"/>',
  'close': '<path d="m6 6 12 12M6 18 18 6"/>',
  'clock': '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  'spark': '<path d="m12 3 2.8 6.2L21 12l-6.2 2.8L12 21l-2.8-6.2L3 12l6.2-2.8Z"/>',
  'info': '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7v.2"/>',
  'layers': '<path d="m12 3 10 5-10 5L2 8Zm-9 9 9 5 9-5M3 17l9 5 9-5"/>',
  'external': '<path d="M14 3h7v7m0-7L10 14M11 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-6"/>',
  'menu': '<path d="M4 6h16M4 12h16M4 18h16"/>',
  panel: '<rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M9 4v16"/>',
  pen: '<path d="M13 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8"/><path d="m17.5 3.5 3 3M10 11l8-8a2.12 2.12 0 0 1 3 3l-8 8-4 1z"/>',
  plus: '<path d="M5 12h14M12 5v14"/>',
  left: '<path d="m15 5-7 7 7 7"/>',
  up: '<path d="M12 20V4m-7 7 7-7 7 7"/>',
  check: '<path d="m5 12 5 5L20 6"/>',
  history: '<path d="M3 5v5h5M3 10a9 9 0 1 1 .9 6M12 7v5l3 2"/>',
  tasks: '<rect x="5" y="4.5" width="14" height="17" rx="2"/><rect x="9" y="2" width="6" height="5" rx="1.6" fill="var(--icon-bg,white)"/><path d="m9 14 2 2 4-5"/>',
  settings: '<path d="m9.5 3 .5-1h4l.8 2.7 2 .9 2.6-1.3 2.1 3.6-2.1 2v4.2l2.1 2-2.1 3.6-2.6-1.3-2 .9L14 22h-4l-.8-2.7-2-.9-2.6 1.3-2.1-3.6 2.1-2V9.9l-2.1-2 2.1-3.6 2.6 1.3 2-.9z"/><circle cx="12" cy="12" r="3.5"/>',
  filter: '<path d="M3 7h5m4 0h9M3 17h9m4 0h5"/><circle cx="10" cy="7" r="2.3"/><circle cx="14" cy="17" r="2.3"/>',
  magic: '<path d="M10 4c1.6 6.3 2.7 7.4 9 9-6.3 1.6-7.4 2.7-9 9-1.6-6.3-2.7-7.4-9-9 6.3-1.6 7.4-2.7 9-9Zm9-3v6m-3-3h6"/>',
  shield: '<path d="m12 2 8 3v6c0 4.7-3.3 8.8-8 11-4.7-2.2-8-6.3-8-11V5z"/><path d="m9 12 2 2 4-4"/>',
  help: '<circle cx="12" cy="12" r="9.5"/><path d="M9.4 9a2.7 2.7 0 1 1 4.1 2.2c-.9.6-1.5 1-1.5 2.3M12 17h.01"/>',
  upload: '<path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3M12 15V3M7 8l5-5 5 5"/>',
  download: '<path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3M12 3v12m-5-5 5 5 5-5"/>',
  refresh: '<path d="M20 4v5h-5m5 0a8.5 8.5 0 1 0 .2 6"/>',
  alert: '<path d="m10.4 4-8 14a1.8 1.8 0 0 0 1.6 2.7h16a1.8 1.8 0 0 0 1.6-2.7l-8-14a1.8 1.8 0 0 0-3.2 0ZM12 9v5m0 3h.01"/>',
  compare: '<path d="M3 7h17l-4-4M21 17H4l4 4M20 7l-4 4M4 17l4-4"/>',
  dots: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  expand: '<path d="M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5"/>',
  pages: '<path d="M10 3h8a2 2 0 0 1 2 2v10H10a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM4 9v9a2 2 0 0 0 2 2h9"/>',
  scan: '<path d="M3 8V5a2 2 0 0 1 2-2h3m8 0h3a2 2 0 0 1 2 2v3M3 16v3a2 2 0 0 0 2 2h3m8 0h3a2 2 0 0 0 2-2v-3M2 12h20M8 8h8m-8 8h8"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 7 0 0 1 16 0"/>',
  exit: '<path d="M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5m-1-8h12l-5-5m5 5-5 5"/>'
};

export type Icon = keyof typeof shapes;
export function icon(name: Icon, size = 18) {
  return new Markup(`<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" width="${size}" height="${size}">${shapes[name]}</svg>`);
}
