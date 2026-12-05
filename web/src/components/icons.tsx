const PATHS: Record<string, string> = {
  grid: '<rect x="3.5" y="3.5" width="7" height="7" rx="2"/><rect x="13.5" y="3.5" width="7" height="7" rx="2"/><rect x="3.5" y="13.5" width="7" height="7" rx="2"/><rect x="13.5" y="13.5" width="7" height="7" rx="2"/>',
  play: '<path d="M7.5 4.8v14.4L19.5 12z"/>',
  folder: '<path d="M3.5 6.8a1.7 1.7 0 0 1 1.7-1.7h4l2 2.3h7.6a1.7 1.7 0 0 1 1.7 1.7v8.7a1.7 1.7 0 0 1-1.7 1.7H5.2a1.7 1.7 0 0 1-1.7-1.7z"/>',
  doc: '<path d="M6.5 3.5h7l4.5 4.5V20a1 1 0 0 1-1 1h-10a1 1 0 0 1-1-1V4.5a1 1 0 0 1 1-1z"/><path d="M13 3.5V8.5h5M8.8 13h6.4M8.8 16.4h4.4"/>',
  cpu: '<rect x="6.5" y="6.5" width="11" height="11" rx="2"/><rect x="9.8" y="9.8" width="4.4" height="4.4" rx="1"/><path d="M9.5 3v3.5M14.5 3v3.5M9.5 17.5V21M14.5 17.5V21M3 9.5h3.5M3 14.5h3.5M17.5 9.5H21M17.5 14.5H21"/>',
  settings: '<circle cx="12" cy="12" r="3.2"/><path d="M12 2.8v2.4M12 18.8v2.4M4.8 12H2.4M21.6 12h-2.4M6.9 6.9 5.2 5.2M18.8 18.8l-1.7-1.7M17.1 6.9l1.7-1.7M5.2 18.8l1.7-1.7"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  archive: '<rect x="3.5" y="4" width="17" height="4" rx="1.2"/><path d="M5 8v11a1.5 1.5 0 0 0 1.5 1.5h11A1.5 1.5 0 0 0 19 19V8M10 12h4"/>',
  more: '<circle cx="5.5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="18.5" cy="12" r="1"/>',
  upload: '<path d="M12 16V5M7.5 9.5 12 5l4.5 4.5"/><path d="M4.5 16.5v3h15v-3"/>',
  download: '<path d="M12 4v11M7.5 10.5 12 15l4.5-4.5"/><path d="M4.5 19.5h15"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
  info: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8.2v.2"/>',
  alert: '<path d="M12 3.5 21 20H3z"/><path d="M12 9.5v4.6M12 17.2v.2"/>',
  bookmark: '<path d="M6.5 3.5h11v17L12 16.5 6.5 20.5z"/>',
  arrowRight: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  chevronRight: '<path d="M9 5.5l6.5 6.5L9 18.5"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
  edit: '<path d="M4 20h4L20 8l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>',
  list: '<path d="M8.5 6.5h12M8.5 12h12M8.5 17.5h12"/><circle cx="4" cy="6.5" r="1"/><circle cx="4" cy="12" r="1"/><circle cx="4" cy="17.5" r="1"/>',
  trash: '<path d="M4.5 7h15M9 7V4.5h6V7M6.5 7l1 13h9l1-13"/><path d="M10.2 11v5.5M13.8 11v5.5"/>',
  activity: '<path d="M3 12h4l2.5-6 4.5 12 2.5-6h4.5"/>',
  checkCircle: '<path d="M8.6 12.2l2.3 2.3 4.6-4.9"/><circle cx="12" cy="12" r="8.5"/>',
  globe: '<circle cx="12" cy="12" r="8.5"/><ellipse cx="12" cy="12" rx="4" ry="8.5"/><path d="M3.8 9h16.4M3.8 15h16.4"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  file: '<path d="M6.5 3.5h7l4.5 4.5V20a1 1 0 0 1-1 1h-10a1 1 0 0 1-1-1V4.5a1 1 0 0 1 1-1z"/><path d="M13 3.5V8.5h5"/>',
  send: '<path d="M20 4 10.5 20l-1.8-7.7L4 10.2z"/><path d="M20 4 8.7 12.3"/>',
  paperclip: '<path d="M20 11.5 11 20.5a5 5 0 0 1-7-7l9.2-9.2a3.3 3.3 0 0 1 4.7 4.7L8.7 18.2a1.7 1.7 0 0 1-2.4-2.4l8.4-8.4"/>',
  spark: '<path d="M12 3.5l1.8 5.2L19 10.5l-5.2 1.8L12 17.5l-1.8-5.2L5 10.5l5.2-1.8z"/>',
  bell: '<path d="M6 9.7a6 6 0 0 1 12 0c0 3.9 1.4 5.4 2.4 6.3H3.6C4.6 15.1 6 13.6 6 9.7z"/><path d="M10 19.3a2.2 2.2 0 0 0 4 0"/>',
  logout: '<path d="M9.5 4.5H5.8a1.3 1.3 0 0 0-1.3 1.3v12.4a1.3 1.3 0 0 0 1.3 1.3h3.7"/><path d="M15 8.2 18.8 12 15 15.8M18.8 12H9.6"/>',
  wallet: '<rect x="3.5" y="6" width="17" height="13" rx="2.2"/><path d="M3.5 9.6h17M15.5 14h2"/>',
  chart: '<path d="M4.5 20h15M7.5 20v-6.5M12 20V7M16.5 20v-9.5"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3.1 2"/>',
  shield: '<path d="M12 3.5 19.5 6v5.6c0 4.4-3 7.5-7.5 8.9-4.5-1.4-7.5-4.5-7.5-8.9V6z"/><path d="M9 12l2.1 2.1 4-4.2"/>',
}

export function Icon({ name, className }: { name: string; className?: string }) {
  return <svg className={'ico ' + (className || '')} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"
    dangerouslySetInnerHTML={{ __html: PATHS[name] || PATHS.info }} />
}
