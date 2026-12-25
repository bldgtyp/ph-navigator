> Split from `context/UI_UX.md` §2 (Pages — narrative). Cross-cutting design
> intent (§0), common elements incl. the DataTable model (§1 / §1.7), flows
> (§3), and the state-indicator cheatsheet (§4) stay in `../../UI_UX.md` —
> read it alongside this page.

# 2.9 Model tab (`/projects/{id}/model`)

**Purpose:** Upload HBJSON exports and view them as an interactive 3D model.
A shipped production surface (`features/model_viewer/`, `ModelTab.tsx`).

## Layout — quadrant overlay over a full-bleed canvas

The viewer is a single full-bleed WebGL canvas (`ViewerCanvas`, mounted from
`ModelViewerStage`) with floating controls pinned to the four corners. Nothing
scrolls; the canvas fills the tab. When no file is present, `ModelEmptyState`
takes the surface instead (with an upload affordance for editors).

- **Top-left — file chip** (`FileChip`): the active HBJSON file name; opens a
  popover to switch between the project's uploaded files, upload a new one
  (editors), or delete one. The active file id is URL state (`?file=`).
- **Top-center — lens bar** (`LensBar`) + theme menu (`ThemeMenu`): switches
  the active "lens" (view mode — building, and others gated by
  `lensAvailability` for the loaded model, e.g. site-sun). Lens digits `1..n`
  and the theme are URL state (`&lens=`, `&theme=`). The Building-only
  **Shading Factor** theme adds a Summer/Winter segmented control; its valid
  choice persists as `&season=summer|winter` even while another theme is active.
- **Bottom-left — legend card** (`LegendCard`): the color legend for the
  active lens. Discrete rows support click-to-filter. Shading Factor instead
  uses a fixed, non-filtering `0.00`–`1.00` continuous scale and reports the
  selected season's Missing aperture count.
- **Bottom-right — camera cluster** (`CameraCluster`) + measure toggle:
  fit / home camera moves and the two-point measure tool.
- **Right — inspector** (`InspectorPanel` / `ElementInspectorPanel`): slides
  in when an element is selected, showing its metadata and (for opaque
  constructions) the layered assembly. Apertures report both seasonal shading
  factors to three decimals, or **Missing** for legacy/null artifact values.
  Selection styling uses the brand `--highlight` token family.

Selection and camera state live in the Zustand `store.ts`. Geometry is built
by `loaders/` (`building.ts` → a per-lens `BatchedMesh` substrate; see the
project memory note) and disposed on file/unmount.

Shading Factor repainting stays on that substrate: changing the theme repaints
the existing batch, while changing only the season rewrites aperture instance
colors without rebuilding geometry or fetching the artifact again. Opaque
Building faces retain their neutral shaded colors.

## Interaction (keyboard, on the canvas)

Model-load failures stay visible in a wrapping, scrollable error panel with the
active filename, full server diagnostic, HTTP status, error code, and request ID
when available. **Copy error details** includes the filename and diagnostic;
clipboard denial leaves the text selectable with a manual-copy notice. Transient
failures offer Retry. Failed requests do not keep showing “Preparing 3D scene”.
The browser logs `model_viewer.load_failed` with file/status/code/request ID for
server correlation, without copying model contents into console logs.

The reader treats type-only `ElectricEquipmentPhProperties` (including the
abridged variant) as the library's empty optional extension. Populated bags
still validate normally, and parsing restores the caller's original JSON.
A stored extraction failure is permanent only under the parser that produced it.
After a parsing-library update (such as a new `honeybee-ph`) the file lists as
pending and the next read parses it again.

Ventilation and hot water systems are told apart by identifier, not by display
name, so systems that share a name are all drawn.

A duct or pipe identifier can repeat: across systems, in the supply and exhaust
lists, or inside one pipe tree. Each drawn element gets its own viewer ID (repeats
are numbered, `duct:x#2`), and the inspector still shows the source identifier.
Repeats often lie on the same line. The one drawn on top answers hover and click;
filter the legend to reach a copy of another kind (supply under exhaust). Two copies
of the same kind on one line cannot be told apart by pointer.

`m` toggles measure, `f` fits, `h` homes, digits pick a lens, `⌘/Ctrl-C`
copies the selected element's identifier. `Esc` cascades: exit measure →
clear selection → clear legend filter → collapse the sun-study bar. Viewer
hotkeys are suppressed while a modal (`.modal-backdrop`) is open or a
text input holds focus.

## Site-sun lens

When the `site-sun` lens is active and the project has a location, a
`SunStudyBar` scrubber appears; without a location, an inline hint prompts the
user to set the project location (Climate tab, §2.8b).

Context shading shows in this lens whether the HBJSON stores it as `Shade` or
`ShadeMesh` objects. Everything that shares a `display_name` is one shade group,
so a Shade and a ShadeMesh with the same name count once in the load summary.

## Access

`project.access_mode === "editor"` enables upload/delete; viewers get
read-only viewing with no file mutations.

---

**Provenance.** The accepted feature UI spec that this surface was built from
lives (archived) at
`planning/archive/dated/2026-06-13/model-viewer/UI_SPEC.md` and `PRD.md` §4
(decisions `decisions.md` D-02..D-14). The narrative above reflects the
shipped `features/model_viewer/` code, which is authoritative.
