# ADR 0004: The app looks and reads like a bench instrument

- Status: proposed (#46), for the owner's review in its pull request
- Date: 2026-12-18
- Amends: ADR 0003, item 9 (GNOME's light and dark styles)

## Context

- **The owner's verdict on 2.0's app:** it "isn't a technical or scientific type design
  appropriate for the application, it looks awful and basic" (#46).
- **What made it look basic:**
  - every figure was a row title and a subtitle in the body font, so a count, a rate and a
    setting looked alike;
  - live data and settings sat in the same white cards;
  - the header said the mode and the counters in plain words, with nothing to see at a glance;
  - bench mode was a switch among others, and a greyed-out run button never said why: on
    2026-12-18 the owner asked why Replay was greyed out (bench mode wasn't armed);
  - the trace and the graph were drawn as a document is, not as a bus analyser draws them.
- **What instruments do:** oscilloscopes, bus analysers and lab supplies put live readings on
  a dark display, in a fixed-width face with their units, beside a lit panel of controls; lamps
  for states; an interlock that says plainly what will drive the output.

## Decision

1. **A panel and its screens.**
   - The panel holds the settings and follows GNOME's light and dark styles, as ADR 0003 said.
   - Live data sits on dark **screens**, the same in both styles: a display doesn't change
     colour with the room.
   - A screen has a short title and, when it transmits, a *Bench only* tag.
2. **Readouts.** A live figure is a caption, a value in Adwaita Mono with tabular figures, and
   its unit beside the value. Its slot is as wide as its longest value, so the layout doesn't
   move as the value changes. Nothing yet is a dash. A stale value is dimmed.
3. **Lamps back up words; they never stand for them.** The header strip has the mode lamp with
   its word (*Listen only*, *Acknowledging*, *Transmitting*), the bus-state lamp with its word
   (*Error active*, *Error passive*, *Bus off*), and TEC and REC. Scenario steps have a lamp
   beside their result. Good is green, a warning amber, bad red, off grey.
4. **The bench interlock is plain to see.**
   - Armed, the header's *Bench* box says *Armed* over hazard stripes, and each transmitting
     page's *TX* tag in the sidebar turns red.
   - Every run button has a line under it saying why it can't start: *Not connected*,
     *Bench mode is off*, *Recording*, *Bench beacon is on*, the run already going, or the
     page's own reason (*No recording*, *The broadcast ID isn't hex*, …). The line is always
     there, empty when the button can start (a static layout).
   - Stop is solid red whenever there is something to stop.
5. **The pages are grouped by what they do to the bus:** *Bus* (Connect, Watch, Record), *Bench*
   (Replay, Create, Simulate, Flood, Scenarios: each can transmit) and *Checks* (Compare, End to
   end). The order and the Alt shortcuts don't change.
6. **The graph is a scope's:** a dotted graticule of 6 by 4 divisions, the time and value
   labels in the fixed-width face, a 2 px trace, a crosshair on hover.
7. **The ECU's own IDs wear identity colours,** in the IDs table and the trace, as a square
   before the ID (the text stays in the screen's ink): the broadcast amber `#d28e05`, read
   requests blue `#338ced`, replies pink `#e24d8b`. The set was checked against the screen's
   colour (`#0f1a1f`) for colour-blind separation and contrast with the dataviz validator, all
   pairs.
8. **The wiring card draws the plug** from its pins, pins 6 and 14 lit in the icon's CAN-H and
   CAN-L colours, so the mirror-image lesson is a picture, not only words.
9. **Behaviour doesn't change.** Arming, the car guard, Stop, the shortcuts and every count are
   as before (CAP-12). The widgets the tests read keep their names.

## Consequences

- **A stylesheet of the app's own,** `canpico_app/style.css`, sets libadwaita's colours and
  the instrument's classes. The app ties its dark rules to libadwaita's style manager, as
  libadwaita's own stylesheets are.
- **The screens are dark in the light style too.** That is deliberate (item 1) and the only
  place the app doesn't follow GNOME's style.
- **Lamps are never alone:** every lamp has its word beside it, so the colours aren't needed
  to read the state (colour-blind users, printouts of the screenshots).
- **Tests check** each interlock reason, the armed display, the groups, the identity colours,
  the plug's pins, the readouts' fixed width, the graph and the light and dark switch.
- **Not checked by the tests:** how it looks. The screenshots in `docs/images` are made under a
  headless display from made-up data, and the owner's GNOME session is the real check
  (`docs/test-plan.md`).
