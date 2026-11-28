# Dashboard page

`index.html`, `style.css`, `app.js`, served by `tools/dashboard.py`. No build step: edit and reload.

## Logo
Replace `logo.svg`. It is shown at 44x36 px in the header and used as the browser-tab icon. Any SVG works; keep it readable at 16 px.

## Icons
Drop files into `icons/`. The bundled set is [Crystal Clear](https://www.softicons.com/system-icons/crystal-clear-icons-by-everaldo-coelho) by Everaldo Coelho (LGPL; unmodified 16 px PNGs, listed in `THIRD-PARTY-NOTICES.md`). The file name is the icon name; `.svg`, `.png` or `.gif`. Nothing is drawn for a name that has no file (star, plus, check and gear fall back to a text mark). Use 16 px images.

| Name | Where | Shown at |
|---|---|---|
| `mods` | Mods tab, modpack header, Filter header | 18 and 32 px |
| `downloads` | Downloads tab, Install mod button | 18 and 14 px |
| `profiles` | Profiles tab | 18 px |
| `logs` | Logs tab | 18 px |
| `tools` | Tools tab | 18 px |
| `people` | Profiles list header | 18 px |
| `game` | Game box header | 18 px |
| `folder` | install path, Backups header | 13 and 16 px |
| `info` | details headers, status bar | 18 and 16 px |
| `star` | default modpack | 12 to 18 px |
| `plus` | import code buttons | 12 px |
| `check` | status bar when the game runs | 16 px |
| `gear` | per-mod menu button | 16 px |

Colors: navy `#26385F`, cobalt `#507DC6`, steel `#A3AEC1`, silver `#D8DFE9`, snow `#F4F7FC` (CSS variables at the top of `style.css`).
