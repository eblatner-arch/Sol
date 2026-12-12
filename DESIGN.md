---
version: alpha
name: Sol Household Finance
description: Calm, high-clarity consumer household budget and ledger interface with warm light paper surfaces, layered charcoal dark mode, tabular financial numerals, and mobile-first touch sheets.
colors:
  bg-canvas: "#f5f2eb"
  bg-paper: "#ffffff"
  bg-subtle: "#eae5da"
  bg-hover: "#e1dbd0"
  bg-sidebar: "#ede9df"
  border-hairline: "rgba(27, 29, 32, 0.08)"
  border-strong: "rgba(27, 29, 32, 0.16)"
  ink-primary: "#1b1d20"
  ink-secondary: "#565b64"
  ink-muted: "#767b85"
  accent-sol: "#c9522b"
  accent-sol-hover: "#b34522"
  accent-sol-soft: "rgba(201, 82, 43, 0.11)"
  accent-income: "#247a57"
  accent-income-soft: "rgba(36, 122, 87, 0.11)"
  accent-flex: "#246fa1"
  accent-flex-soft: "rgba(36, 111, 161, 0.11)"
  accent-fixed: "#be7416"
  accent-fixed-soft: "rgba(190, 116, 22, 0.12)"
  accent-danger: "#c43b35"
  accent-danger-soft: "rgba(196, 59, 53, 0.11)"
  status-warning: "#be7416"
typography:
  sans:
    fontFamily: Plus Jakarta Sans
    fontSize: 14.5px
    fontWeight: 400
    lineHeight: 1.5
  mono:
    fontFamily: JetBrains Mono
    letterSpacing: -0.02em
  page-heading:
    fontFamily: Plus Jakarta Sans
    fontSize: 20px
    fontWeight: 700
    lineHeight: 1.15
    letterSpacing: -0.025em
  panel-title:
    fontFamily: Plus Jakarta Sans
    fontSize: 15.5px
    fontWeight: 700
    letterSpacing: -0.02em
  kpi-value:
    fontFamily: Plus Jakarta Sans
    fontSize: 22px
    fontWeight: 700
    letterSpacing: -0.03em
  kpi-label:
    fontFamily: Plus Jakarta Sans
    fontSize: 11px
    fontWeight: 700
    letterSpacing: 0.055em
rounded:
  sm: 10px
  md: 14px
  lg: 20px
---

## Overview

Sol is a self-hosted household budget, spending plan, recurring bills, and net worth web application built for both desktop browsers and mobile Home Assistant Ingress. Its visual system pairs warm, calm paper surfaces in light mode and deep layered charcoal in dark mode with crisp tabular numerals, semantic financial accents, and touch-friendly bottom sheets.

## Colors

- Use `bg-canvas` for the page backdrop, `bg-paper` for elevated panels and cards, `bg-subtle` for nested chips and secondary controls, and `bg-hover` for hover feedback.
- Reserve `accent-sol` for primary calls to action, active navigation state, focus rings, and the net worth curve.
- Encode financial semantics consistently: `accent-income` for positive inflows and healthy status, `accent-danger` for over-budget amounts, alerts, and destructive actions, `accent-fixed` for bills and warnings, and `accent-flex` for linked transfers and informational badges.
- Reference only defined custom properties from the root token set; never invent unmapped aliases such as `--accent-primary`, `--accent-positive`, `--border-subtle`, or `--bg-surface`.

## Themes

The application defaults to Light mode and switches to Dark mode via `[data-theme="dark"]` on `document.documentElement`. Dark mode uses layered charcoal neutrals with zero purple tint.

| Token | Light (Default) | Dark (`[data-theme="dark"]`) |
| --- | --- | --- |
| `bg-canvas` | `#f5f2eb` | `#121417` |
| `bg-paper` | `#ffffff` | `#1b1e24` |
| `bg-subtle` | `#eae5da` | `#242830` |
| `bg-hover` | `#e1dbd0` | `#2e333d` |
| `bg-sidebar` | `#ede9df` | `#16181c` |
| `border-hairline` | `rgba(27, 29, 32, 0.08)` | `rgba(242, 243, 245, 0.08)` |
| `border-strong` | `rgba(27, 29, 32, 0.16)` | `rgba(242, 243, 245, 0.18)` |
| `ink-primary` | `#1b1d20` | `#f2f3f5` |
| `ink-secondary` | `#565b64` | `#a6acb6` |
| `ink-muted` | `#767b85` | `#7d8490` |
| `accent-sol` | `#c9522b` | `#de6841` |
| `accent-sol-hover` | `#b34522` | `#ea7a55` |
| `accent-sol-soft` | `rgba(201, 82, 43, 0.11)` | `rgba(222, 104, 65, 0.16)` |
| `accent-income` | `#247a57` | `#38bd86` |
| `accent-income-soft` | `rgba(36, 122, 87, 0.11)` | `rgba(56, 189, 134, 0.15)` |
| `accent-flex` | `#246fa1` | `#4da4dc` |
| `accent-flex-soft` | `rgba(36, 111, 161, 0.11)` | `rgba(77, 164, 220, 0.15)` |
| `accent-fixed` | `#be7416` | `#e29b35` |
| `accent-fixed-soft` | `rgba(190, 116, 22, 0.12)` | `rgba(226, 155, 53, 0.15)` |
| `accent-danger` | `#c43b35` | `#e3645e` |
| `accent-danger-soft` | `rgba(196, 59, 53, 0.11)` | `rgba(227, 100, 94, 0.15)` |
| `status-warning` | `#be7416` | `#e29b35` |

## Typography

- Use `Plus Jakarta Sans` for all UI copy and financial figures; apply `tabular-nums` (`.num`) to every monetary amount, percentage, count, and date column so figures align vertically.
- Reserve `JetBrains Mono` (`.mono`) for technical identifiers such as ISO dates, account masks, ZPIDs, and regex patterns rather than body copy or balances.
- Load every weight used by the stylesheet (`400`, `500`, `600`, `700`, `800`) so display figures and headings never fall back to synthetic bolding.

## Layout

- Desktop uses a two-column shell with a sticky left sidebar (`244px`) and a centered workspace capped at `1160px`; below `780px`, collapse the sidebar into a swipe-accessible mobile drawer triggered by the topbar menu button or a horizontal right-swipe gesture.
- Use a sticky translucent topbar for the active view title, month stepper (on month-scoped tabs), notifications bell, and theme toggle.
- Respect iOS safe-area insets on mobile drawers, bottom sheets, toasts, and scrollable content containers so controls never collide with home indicators or notches.

## Elevation & Depth

- Separate panels from the canvas with a `1px` `border-hairline` border and soft `--shadow-paper` elevation rather than heavy drop shadows or decorative gradients.
- Elevate overlays (`SheetModal`, confirmation dialogs, mobile drawer, and toasts) with `--shadow-modal` over a dimmed backdrop.

## Shapes

- Apply `rounded.sm` (`10px`) to form inputs and nested alert cards, `rounded.md` (`14px`) to panels and KPI cards, `rounded.lg` (`20px`) to centered desktop modals, and full pills (`999px`) to filter chips, badges, search inputs, and icon buttons.
- On mobile viewports (`<= 780px`), anchor `SheetModal` to the bottom edge with square bottom corners (`border-bottom-left-radius: 0`, `border-bottom-right-radius: 0`) and a top grab handle.

## Components

- Route all modal forms, inspectors, and confirmation prompts through `SheetModal` and `ConfirmProvider` (`useConfirm`) rather than native browser dialogs, which are suppressed inside Home Assistant iOS Ingress iframes.
- Use `.badge` with semantic variants (`badge-income`, `badge-danger`, `badge-fixed`, `badge-flex`, `badge-neutral`) for inline status tags rather than ad-hoc unstyled classes.
- Use `.pill-rail` with `.filter-pill` for horizontal sub-navigation and filter chips, and `.segmented` for compact mutually exclusive view toggles.

## Do's and Don'ts

- Do keep every view compact, calm, and scannable on mobile screens without horizontal page overflow.
- Don't introduce purple accents or purple-tinted backgrounds in dark mode.
- Don't use native `window.confirm`, `window.alert`, or `window.prompt` dialogs.
- Don't use Fixed/Flex budget bucket terminology in user-facing category UI.
