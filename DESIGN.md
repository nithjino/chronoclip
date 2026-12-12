---
name: TimeLapse
description: A dark, quiet workbench for turning UniFi Protect footage into timelapse exports.
colors:
  canvas: "#111214"
  panel: "#1a1b1e"
  control: "#232529"
  hover: "#303237"
  hairline: "rgb(240 242 248 / 10%)"
  ink: "#f2f3f5"
  ink-secondary: "#bec1c8"
  ink-muted: "#9b9fa9"
  signal-amber: "#ffc857"
  signal-amber-hover: "#ffd682"
  amber-ink: "#221a0c"
  ok-green: "#71cba2"
  fault-coral: "#ff9996"
  backdrop: "rgb(0 0 0 / 68%)"
  selection: "rgb(255 200 87 / 28%)"
typography:
  login-title:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "28px"
    fontWeight: 500
    lineHeight: "36px"
  headline:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "22px"
    fontWeight: 500
    lineHeight: "28px"
  dialog-title:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "18px"
    fontWeight: 500
    lineHeight: "28px"
  touch-input:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "16px"
    fontWeight: 400
    lineHeight: "20px"
  title:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "15px"
    fontWeight: 500
    lineHeight: "20px"
  body:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "20px"
    fontFeature: "tnum"
  label:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 500
    lineHeight: "20px"
  caption:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: "16px"
  mono:
    fontFamily: "ui-monospace, SFMono-Regular, Consolas, Liberation Mono, monospace"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: "20px"
rounded:
  progress: "4px"
  control: "8px"
  toast: "12px"
  panel: "16px"
  dot: "50%"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
  xxl: "32px"
components:
  button-primary:
    backgroundColor: "{colors.signal-amber}"
    textColor: "{colors.amber-ink}"
    typography: "{typography.title}"
    rounded: "{rounded.control}"
    height: "44px"
    width: "100%"
  button-primary-hover:
    backgroundColor: "{colors.signal-amber-hover}"
  button-secondary:
    backgroundColor: "{colors.control}"
    textColor: "{colors.ink-secondary}"
    typography: "{typography.label}"
    rounded: "{rounded.control}"
    padding: "4px 12px"
    height: "36px"
  button-secondary-hover:
    backgroundColor: "{colors.hover}"
    textColor: "{colors.ink}"
  button-small:
    backgroundColor: "{colors.control}"
    textColor: "{colors.ink-secondary}"
    rounded: "{rounded.control}"
    padding: "4px 8px"
    height: "32px"
  button-text:
    textColor: "{colors.ink-secondary}"
    rounded: "{rounded.control}"
    padding: "4px 8px"
    height: "32px"
  input:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.control}"
    padding: "0 12px"
    height: "40px"
  camera-option:
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    padding: "8px 12px"
    height: "56px"
  camera-option-selected:
    backgroundColor: "{colors.control}"
  speed-option:
    textColor: "{colors.ink-secondary}"
    rounded: "{rounded.control}"
    height: "36px"
  speed-option-selected:
    textColor: "{colors.signal-amber}"
  segmented-control:
    backgroundColor: "{colors.canvas}"
    rounded: "{rounded.toast}"
    padding: "4px"
  segmented-control-selected:
    backgroundColor: "{colors.hover}"
    textColor: "{colors.ink}"
    height: "32px"
  panel:
    backgroundColor: "{colors.panel}"
    rounded: "{rounded.panel}"
    padding: "24px"
  toast:
    backgroundColor: "{colors.control}"
    rounded: "{rounded.toast}"
    padding: "12px"
---

# Design System: TimeLapse

## Overview

**Creative North Star: "The Workbench"**

TimeLapse is a plain, well-kept tool laid out on a dark bench. Everything on it is there to be used: a camera list, a time range, a speed, two frames to check, one button to start, and a list of exports that tells you exactly where each one stands. Nothing is ornamental. Labels say what a control does in the product's own words (Daily Automation, Export Job), and numbers sit in tabular figures so sizes, times and progress line up and can be compared at a glance.

The surface is dark and flat. Depth comes from three close tones (canvas, panel, control) and 1px hairlines, never from shadows or glow. One warm color, Signal Amber, marks the single thing that matters in each place: the primary action, the current selection, an export in progress, keyboard focus. Green and coral appear only as small status signals. The type is one family, Geist, at a narrow range of sizes and two weights, so hierarchy comes from placement and spacing more than from scale.

This system rejects four looks by name: anything that resembles Ubiquiti's UniFi consoles (the project is independent and must not look official), generic SaaS styling (purple gradients, glows, glassy cards, emoji, big hero numbers), surveillance-ops styling (red alerts, scanlines, CCTV-monitor or hacker aesthetics), and a light theme. The dashboard is dark-only.

**Key Characteristics:**
- Dark-only, flat, tonal layering with hairline borders
- One accent, Signal Amber, spent on one thing per region
- Single typeface (Geist variable) with tabular numbers throughout
- Dense but calm: 4px base rhythm, 8px control radius, 16px panel radius
- Status shown by small 8px dots and short words, not banners or fills
- Layout reflows by container width so the panel works in split screens

## Colors

A near-black neutral ramp with cool-grey ink, one warm amber signal, and two muted status hues.

### Primary
- **Signal Amber** (#ffc857): the primary button fill, selected camera border (at 55% alpha), selected speed text, progress fill, running-job dot, storage-low dot, the brand mark, focus outlines and native `accent-color`. Hover lightens to #ffd682. Text on amber is **Amber Ink** (#221a0c), never white.

### Neutral
- **Canvas** (#111214): the page background, and the inset background of inputs, previews and the segmented control.
- **Panel** (#1a1b1e): panels and dialogs.
- **Control** (#232529): resting buttons, selected camera cards, toasts.
- **Hover** (#303237): hovered controls, the checked segment, the empty progress track.
- **Hairline** (rgb(240 242 248 / 10%)): every border and divider.
- **Ink** (#f2f3f5): headings, values, input text, hovered text.
- **Ink Secondary** (#bec1c8): button labels, field labels, ranges and descriptions.
- **Ink Muted** (#9b9fa9): counts, file names, notes, placeholders, the idle status dot.
- **Backdrop** (rgb(0 0 0 / 68%)): the dimmed page behind an open dialog.
- **Selection** (rgb(255 200 87 / 28%)): text selection highlight. The text cursor is Signal Amber, and scrollbars use Hover on Canvas.

### Status
- **OK Green** (#71cba2): connected server and completed-job dots only.
- **Fault Coral** (#ff9996): failed-job dot, error text and the hover color of destructive text buttons.

### Named Rules
**The One Signal Rule.** Signal Amber marks the single most important thing in a region. If two amber elements compete in the same panel section, one of them is wrong.

**The Dot Not Flood Rule.** Status color lives in an 8px dot or a line of text. Never fill a card, row or banner with green, amber or coral.

## Typography

**Body and Display Font:** Geist (self-hosted variable woff2, weights 100–900), falling back to `system-ui, sans-serif`. Neutral, slightly technical, very legible at 13–14px.
**Mono Font:** `ui-monospace, SFMono-Regular, Consolas, Liberation Mono, monospace`, for file paths and preview timestamps only.

All text uses `font-variant-numeric: tabular-nums` from `:root`.

### Hierarchy
- **Login Title** (500, 28px, 36px line height): the sign-in card heading only.
- **Headline** (500, 22px, 28px): panel headings such as "New export", "Export activity", "Daily automations".
- **Dialog Title** (500, 18px): dialog headings; the brand name uses the same size at 600.
- **Title** (500, 15px, 20px): form section headings, job and automation names, the primary button label.
- **Body** (400, 14px, 20px): default text and input values.
- **Label** (500, 13px): button labels; secondary text such as field labels, ranges and notes uses the same 13px at weight 400.
- **Caption** (400, 12px, 16px): `small` metadata, file names, progress details, daily tags.
- **Mono** (400, 13px / 12px in captions): file paths and frame timestamps.
- **Touch Input** (400, 16px): login inputs, and every input under 680px, so phones don't zoom on focus.

**The Two Weights Rule.** Use 400 and 500. The primary button (600) and the brand name (600) are the only exceptions.

## Layout

- **Shell:** max width 1504px, centered, 32px side padding (20px under 1100px, 12px under 680px). A 72px top bar sits above a hairline.
- **Workspace:** two columns at a 12fr / 13fr ratio with 24px gaps: the export form on the left, export activity and Daily Automations stacked on the right. One column under 960px.
- **Panels:** 24px padding (20px under 1100px, 16px under 680px). Each panel is a size container; its contents reflow at 520px, 420px and 360px of panel width, not viewport width.
- **Rhythm:** 4px base. Common steps are 4, 8, 12, 16, 24 and 32px. Form sections are separated by 16px padding and a hairline, not by cards.
- **Grids inside the form:** two-up for cameras, date fields and previews (8–12px gaps); five-up for speeds.
- **Lists:** job and automation rows are separated by hairlines with 16px vertical padding, not boxed. The job list scrolls after five rows.
- **Touch:** under 680px, inputs go to 16px text and small buttons grow to 40px high.

## Elevation & Depth

Flat. There are no `box-shadow`s anywhere in the system. Depth is tonal: Canvas (lowest) → Panel → Control → Hover, with Hairline borders defining every edge. The only overlay effect is the dialog backdrop (`rgb(0 0 0 / 68%)`).

**The No Shadow Rule.** Separate things with a tone step or a hairline. If something seems to need a shadow to stand out, it needs a different tone or less around it instead.

## Shapes

- **Control radius (8px):** buttons, inputs, selects, camera cards, speed chips, preview frames.
- **Toast radius (12px):** toasts, inline errors, the segmented-control track.
- **Panel radius (16px):** panels and dialogs.
- **Progress radius (4px):** the 8px-tall progress bar.
- **Round:** 8px status dots and the 16px spinner.
- **Borders:** always 1px Hairline. Selection changes the border color (amber at 55%), never its width.
- **Icons:** Lucide, 16px, 1.5px stroke, round caps and joins, inline SVG with `currentColor`.
- **Brand mark:** a 36px corner-bracket frame (viewfinder corners) around a "TL" monogram, stroked in Signal Amber.

## Components

### Buttons
Quiet by default; only one is loud.
- **Primary** (Start export, Sign in): full width, 44px, Signal Amber fill, Amber Ink 15px/600 label, no border. Hover #ffd682.
- **Secondary** (default `button`): Control fill, Hairline border, Ink Secondary 13px/500 label, 36px high, 4px 12px padding, 8px gap for a leading icon. Hover goes to Hover fill and Ink text.
- **Small** (Download, Play on job rows): as secondary at 32px high with 4px 8px padding.
- **Text** (Refresh, Cancel, Delete, Remove): transparent fill and border, 32px high. Destructive text buttons turn Fault Coral on hover.
- **Icon** (info, dialog close, toast dismiss): 32×32 transparent square.
- **States:** focus shows a 2px Signal Amber outline at 2px offset; disabled drops to 60% opacity. Transitions are 140ms on background, border and color.

### Inputs and selects
40px high (44px on login), Canvas fill so they read as inset, Hairline border, 12px side padding, 14px Ink text. Hover strengthens the border to Ink Muted. Disabled keeps full opacity with muted text. Field labels sit 4px above in 13px Ink Secondary.

### Camera option (signature)
A 56px tile with a native checkbox, the camera name in Ink and model plus connection in Caption below. Hover fills with Control. Checked tiles take Control fill and a 55%-alpha Signal Amber border.

### Speed chips and segmented control
Speed chips are five equal 36px chips with hidden radios; the checked chip turns its label Signal Amber. The segmented control (Full day / Exact range) is a Canvas track with 4px padding and 12px radius; the checked segment is a Hover-filled 32px pill with Ink text.

### Frame preview
A 16:9 Canvas frame at 8px radius with the image `object-fit: contain`, captioned below with "Start"/"End" and a mono timestamp.

### Job row (signature)
Name (Title) with an optional "Daily" caption tag; range, date and speed in 13px Ink Secondary; status at top right as an 8px dot plus word (amber Exporting, green Ready, coral Failed); file size beneath. A running job shows an 8px amber progress bar with percentage, transferred size and rate in Caption. When Protect doesn't report the total size, the bar shows a sliding amber band instead of a fill. The footer holds a collapsible "File name" (mono path, select-all) and right-aligned actions.

### Daily Automation row
Name in Title, cameras and state/speed in 13px Ink Secondary, "Last processed day" in Caption. A paused automation's "Needs attention" is Signal Amber, and its error is Fault Coral. Start/Stop as a small button and Remove as a text button, aligned right.

### Dialogs and toasts
Dialogs use Panel fill, 16px radius, a hairline-separated 16px 20px heading with an icon close button; content rows are split by hairlines. Toasts stack bottom-right (max 400px), Control fill, 12px radius, 12px padding, with an icon, message and dismiss button. Error toasts color only their icon Fault Coral.

## Do's and Don'ts

### Do:
- **Do** keep every surface on the Canvas → Panel → Control → Hover ramp with 1px Hairline borders.
- **Do** spend Signal Amber (#ffc857) on one element per region: the primary action, the selection, progress or focus.
- **Do** show status as an 8px dot plus a short word.
- **Do** use Geist at 400 or 500 with tabular numbers, and mono only for paths and timestamps.
- **Do** use Lucide icons at 16px with a 1.5px stroke, inline and `currentColor`.
- **Do** reflow panel contents with container queries so the form works at any panel width.
- **Do** keep 2px Signal Amber focus outlines on every interactive element and honor `prefers-reduced-motion`.

### Don't:
- **Don't** add `box-shadow`, glow, blur or gradients. The one exception is the hard-edged sliding band on a progress bar of unknown length.
- **Don't** imitate Ubiquiti's UniFi consoles: no UniFi blue, no UniFi icons or layout cues.
- **Don't** use generic SaaS styling: purple gradients, glassy cards, emoji or oversized hero statistics.
- **Don't** use surveillance-ops styling: red alert fills, scanlines, CCTV-monitor frames or terminal-green text.
- **Don't** add a light theme; the dashboard is dark-only (`color-scheme: dark`).
- **Don't** fill rows, cards or banners with status colors.
- **Don't** put white text on Signal Amber; use Amber Ink (#221a0c).
- **Don't** introduce a second typeface or weights beyond 400, 500 and 600.
