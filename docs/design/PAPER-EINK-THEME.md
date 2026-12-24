# "Paper" look — kept for an e-ink device (owner, 2026-11-16)

Not used in the phone app. Kept for a future e-ink Homelab screen (xiao-ereader / E ink reader projects).
Mock-up: `paper-eink-home.dc.html` (also on the canvas "Homelab app redesigns", artboard H-Paper).

Why it suits e-ink: no fills or gradients, hairline rules instead of cards, black text on paper, one accent
used only for words, nothing that animates; a status written as a sentence ("All is well on GAMING_PC.") instead
of gauges, so a partial refresh rewrites only a line.

| Token | Value | E-ink (1-bit / 4-grey) |
|---|---|---|
| Paper (background) | #F3EFE6 | white |
| Ink (text) | #23201B | black |
| Muted text | #6B6458 | grey 2 (4-grey panels) / black at smaller size (1-bit) |
| Rules | #D8D1C2, 1 px | grey 1 / dotted black |
| Accent (READY label only) | #7A2E1A | black + bold capitals |

Type: headings Literata (serif) 34 / 20 / 18 px, body Inter 14–15 px, labels 12 px bold capitals.
Layout: one column, 24 px side margins, sections separated by 1 px rules, links as "Name →" text, bottom bar
of five words with the open one underlined. Progress = a 2 px line.
Sections on Home: date + title · status sentence · READY item · CONTINUE LISTENING with a progress line · shortcuts.
