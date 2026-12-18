---
name: Chronoclip
description: Studio + Workbench. A dark editing studio for turning UniFi Protect footage into timelapse exports.
colors:
  canvas: "#0a0a0b"
  sidebar: "#161618"
  panel: "#19191b"
  control: "#242427"
  hover: "#2e2e32"
  divider: "#313134"
  ink: "#f1f1f2"
  ink-muted: "#a3a3a9"
  signal-orange: "#ff7647"
  signal-orange-hover: "#ff8c63"
  orange-ink: "#1c0c05"
  orange-soft: "rgb(255 118 71 / 14%)"
  ok-green: "#5fd39a"
  caution: "#ffb35c"
  fault: "#ff8f85"
  backdrop: "rgb(0 0 0 / 68%)"
typography:
  page-title:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "28px"
    fontWeight: 600
    lineHeight: "36px"
  section-title:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "18px"
    fontWeight: 600
    lineHeight: "26px"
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
  caption:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: "16px"
  timecode:
    fontFamily: "IBM Plex Mono, ui-monospace, monospace"
    fontSize: "14px"
    fontWeight: 500
    lineHeight: "20px"
  estimate:
    fontFamily: "IBM Plex Mono, ui-monospace, monospace"
    fontSize: "27px"
    fontWeight: 500
    lineHeight: "1"
rounded:
  progress: "3px"
  control: "6px"
  frame: "8px"
  panel: "12px"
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
    backgroundColor: "{colors.signal-orange}"
    textColor: "{colors.orange-ink}"
    typography: "{typography.title}"
    rounded: "{rounded.control}"
    height: "48px"
  button-primary-hover:
    backgroundColor: "{colors.signal-orange-hover}"
  button-secondary:
    backgroundColor: "{colors.control}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    height: "40px"
  button-icon:
    textColor: "{colors.ink-muted}"
    rounded: "{rounded.control}"
    height: "40px"
    width: "40px"
  input:
    backgroundColor: "{colors.control}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    height: "44px"
  camera-row-selected:
    backgroundColor: "{colors.orange-soft}"
    rounded: "{rounded.control}"
  speed-option-selected:
    backgroundColor: "{colors.orange-soft}"
    textColor: "{colors.signal-orange}"
  segmented-control:
    backgroundColor: "{colors.canvas}"
    rounded: "{rounded.frame}"
    padding: "4px"
  segmented-control-selected:
    backgroundColor: "{colors.control}"
    textColor: "{colors.ink}"
  panel:
    backgroundColor: "{colors.panel}"
    rounded: "{rounded.panel}"
    padding: "32px"
---

# Design System: Chronoclip

## Overview

**Creative North Star: "Studio + Workbench"**

Chronoclip looks like a small editing studio. Create puts the footage in the middle, like a video editor: cameras on the left, the start and end frames compared in one viewer, a timeline below and export settings on the right. Exports is a playback library. Daily Automations is a list of standing jobs beside a form to make a new one. An activity strip along the bottom keeps a running export in view on every screen.

The surface is near-black and mostly flat. Signal Orange marks what the user is acting on: the current view, the selected cameras and speed, the timeline handles, progress and the primary action. Green, caution amber and coral appear only as status words with an icon. Interface text is Geist; timecodes, transfer figures and the estimated length use IBM Plex Mono, so they read like an editor's counters.

Avoid four looks: anything resembling Ubiquiti's UniFi consoles (the project is independent), generic SaaS styling (purple gradients, glassy cards, emoji, hero numbers), surveillance-ops styling (red alert fills, scanlines, CCTV frames), and a light theme.

**Key characteristics:**
- Dark only, with tonal layers (canvas, sidebar, panel, control) and 1px dividers
- One accent, Signal Orange, with dark text on top of it
- Geist for interface text and IBM Plex Mono for numbers that move
- Three views behind hash links, sharing one shell, one event stream and one activity strip
- The desktop layout fits 1440 × 900 without scrolling; phones get one scrolling column and bottom navigation

## Colors

### Accent
- **Signal Orange** (#ff7647): active tab underline and label, selected camera border (55% alpha) and fill (14% alpha), selected speed, timeline handles and range fill, IN/OUT labels, progress, the primary button, focus outlines and `accent-color`. Hover is #ff8c63. Text on orange is **Orange Ink** (#1c0c05), never white.

### Neutral
- **Canvas** (#0a0a0b): page background, viewer stage, segmented-control track.
- **Sidebar** (#161618): camera sidebar, export settings, activity strip, bottom navigation.
- **Panel** (#19191b): forms, queue cards, dialogs, menus.
- **Control** (#242427): inputs, buttons, the checked segment, empty progress tracks.
- **Hover** (#2e2e32): hovered buttons.
- **Divider** (#313134): every border and rule.
- **Ink** (#f1f1f2) and **Ink Muted** (#a3a3a9).

### Status
Each status color appears beside a word and an icon, never on its own.
- **OK Green** (#5fd39a): Ready, Active, server connected.
- **Caution** (#ffb35c): Paused, rate limited, low disk space, a nearly full storage meter.
- **Fault** (#ff8f85): Failed, error text, hovered delete buttons.

## Typography

- **Geist** (self-hosted variable woff2) at 400, 500 and 600. Page titles 28px/600, section titles 18px/600, names and button labels 15px/500, body 14px, captions 12px. Tabular numbers everywhere.
- **IBM Plex Mono** (self-hosted 400 and 500 woff2, SIL OFL; see `static/IBM-PLEX-MONO-LICENSE.txt`) for IN/OUT timecodes, ruler labels, speeds, the estimated length (27px/500), progress percentages, byte counts and file names.
- Inputs are at least 15px so phones don't zoom on focus.

## Layout

- **Shell:** a 62px header (brand, view tabs, server status, account menu), the current view, and a 64px activity strip that only appears while exports are queued or running.
- **Create (desktop):** 254px camera sidebar, a centered stage, and a 342px export settings column. The stage is a CSS size container: the 16:9 viewer and the timeline share one width, as wide as the stage's height allows, so the viewer grows when the sidebar is closed. Start export stays visible without scrolling at 1440 × 900.
- **Exports:** a 500px list (queue, filters, history, Older exports) beside a sticky player with file details.
- **Daily Automations:** the automation list beside a 460px creation form.
- **Narrowing:** below 1100px the sidebar starts closed and the library and automations stack. Below 860px everything becomes one scrolling column: cameras open from a compact picker as a drawer, the view tabs move to a fixed bottom bar, and the activity strip shrinks to one line above it. Safe-area insets are respected and touch targets are at least 44px.

## Elevation and shapes

Tones and dividers separate surfaces. Shadows are only used on things that float above the page: toasts, the account menu, the phone camera drawer, and the white divider handle in the viewer. Radii are 6px for controls, 8px for frames and the segmented track, 12px for panels and dialogs.

Icons are Lucide (16–20px, 1.75 stroke, `currentColor`, inline SVG). The brand mark is two bars and a play triangle in Signal Orange, also used for the favicon.

## Components

### Comparison viewer (signature)
A 16:9 stage holding the start frame and the end frame at the same scale and crop. In Compare, a white vertical divider starts at 50%; the start frame shows to its left and the end frame to its right, with mono **IN** and **OUT** timecodes in the upper corners. A transparent range input covering the stage moves the divider by drag, swipe or arrow keys; Enter or a double-click recenters it. The divider never changes export times or loads frames. Start and End show one frame at full width. Live fallbacks read **LIVE**, and a missing frame is explained in its own half.

### Timeline ruler (signature)
The selected day from 00:00 to 24:00 with hour ticks, an orange-tinted selection, and two orange handles, which are native range inputs in 5-minute steps. The handles and the date and time fields stay in sync. Moving a handle from Full day switches to Exact range. The ruler is hidden for ranges it cannot show exactly, such as overnight or multi-day ranges; it never clamps them.

### Camera rows
A thumbnail, the camera name, model and any non-connected state, and a custom checkbox. Selected rows get an orange border and soft orange fill. Thumbnails load lazily, two at a time, once rows are visible.

### Activity strip and queue
The strip shows the leading job's camera, range and speed, an orange status word, a progress bar (indeterminate when the size is unknown), percentage, bytes and rate, a "+N more" count and View exports. The Exports view lists every queued and running job above the history, each with Cancel. The Exports tab carries a count of active jobs.

### History rows
A neutral film placeholder (no Protect frame per row), name with an optional Daily badge, range and speed, size, and a status word. Ready rows open in the player; failed and cancelled rows offer Retry and Delete. The selected row has the orange selection treatment.

### Buttons
Primary is orange and spent on one action per view (Start export, New export, Create Daily Automation, Sign in). Secondary buttons are Control-filled with a divider border. Icon buttons are 40px squares. Every destructive action asks for confirmation.

## Do's and Don'ts

### Do
- **Do** keep surfaces on the Canvas, Sidebar, Panel and Control tones with Divider borders.
- **Do** use Signal Orange for selection, progress, handles and the one primary action per view.
- **Do** pair every status color with a word and an icon.
- **Do** use IBM Plex Mono for timecodes and transfer figures, and Geist for everything else.
- **Do** keep 2px orange focus outlines and honor `prefers-reduced-motion`.

### Don't
- **Don't** imitate UniFi or Ubiquiti visuals, and keep the independence disclaimer.
- **Don't** add a light theme, gradients, glows or glassy cards.
- **Don't** put white text on orange.
- **Don't** fill whole rows or banners with status colors. The one exception is the caution-tinted error box on a paused automation, which carries its recovery step.
