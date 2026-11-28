# Dashboard page

`index.html`, `style.css`, `app.js`, served by `tools/dashboard.py`. No build step: edit and reload.

## Logo
Replace `logo.svg` with anything. It is shown at 46x46 px in the header and is the browser-tab icon. The bundled emblem is a layered SVG you can open in Inkscape, Figma or Affinity Designer. Its groups, bottom to top, are also the recipe for this kind of 2008 icon:

1. **shadow**: blurred dark ellipses under the shape.
2. **metal-body**: the shape copied down three times with a dark gradient; it makes the thick side.
3. **recess**: a light 5 px lip along the lower edge of the hole, then a dark rim.
4. **glass**: the blue fill, a pale reflection on the upper half, a cyan glow at the bottom and thin rim lights.
5. **metal-face**: a silver gradient with light and dark bands, horizontal grain noise, a sheen, crisp bevels (light on top edges, dark on bottom edges) and a thin dark outline.

The grain uses `mix-blend-mode` and an SVG turbulence filter, so it shows in browsers but may not in Figma or Illustrator; there, add `brushed-metal.png`-style noise by hand.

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
