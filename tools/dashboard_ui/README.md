# Dashboard page

`index.html`, `style.css`, `app.js`, served by `tools/dashboard.py`. No build step: edit and reload.

## Logo
Replace `logo.svg` with anything. It is shown at about 46x43 px in the header and is the browser-tab icon. The bundled emblem is a layered SVG you can open in Inkscape, Figma or Affinity Designer and keep editing. Layers, bottom to top, which is also the recipe for this kind of 2008 icon:

1. **shadow**: a blurred dark ellipse under the shape.
2. **extrusion**: the same shape copied down and right, filled dark grey; it makes the thick side.
3. **recess**: a dark outline around the hollow, with a light 3 px edge below it.
4. **glass**: the hollow filled with a blue gradient (light on top), a glow at the bottom and a white gloss shape on the upper half.
5. **face**: the shape filled with a silver gradient that alternates light and dark bands.
6. **bevel**: the shape's outline in white, shifted down-right and blurred, plus one in dark shifted up-left, both clipped to the shape.
7. **brushed**: horizontal noise (`feTurbulence` stretched along x) clipped to the shape at about 50 % opacity.
8. **outline**: a 3 px dark grey stroke.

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
