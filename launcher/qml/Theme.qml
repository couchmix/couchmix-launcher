// The launcher's colours and type: graphite with signal orange, light or
// dark as Settings' Appearance says (milestone 014). The colours are the
// mockups' theme() (docs/design/), worked out in Python
// (couchmix_launcher/theme.py) and handed over as backend.theme; switching
// the appearance hands over the other set, and every binding follows.
pragma Singleton
import QtQuick

QtObject {
    readonly property var v: backend.theme
    readonly property bool light: v.light === true
    readonly property color ground: v.ground  // the background
    readonly property color raised: v.raised  // panels, a step from the ground
    readonly property color raised2: v.raised2  // a panel's focused row, the avatar
    readonly property color text: v.text
    readonly property color muted: v.muted
    readonly property color ring: v.ring  // focus: the accent, deepened to hold 3:1
    readonly property color accent: v.accent
    readonly property color onAccent: v.onAccent
    readonly property color sky: v.sky  // downloading
    readonly property color coral: v.coral  // can't be played, failed
    readonly property color scrim: v.scrim  // behind a menu: the ground, 86%
    readonly property color dim: v.dim
    readonly property string sans: "Figtree"  // launcher/fonts, loaded by app.py
    readonly property int quick: 150  // focus moves
    readonly property int fade: 180  // screens

    // The mockups' stroke icons, 24 by 24 SVG paths (Icon.qml draws them).
    readonly property var icons: ({
        gear: "M19.11 9.94L21.48 10.5L21.48 13.5L19.11 14.06L18.48 15.56L19.77 17.64L17.64 19.77L15.56 18.48L14.06 19.11L13.5 21.48L10.5 21.48L9.94 19.11L8.44 18.48L6.36 19.77L4.23 17.64L5.52 15.56L4.89 14.06L2.52 13.5L2.52 10.5L4.89 9.94L5.52 8.44L4.23 6.36L6.36 4.23L8.44 5.52L9.94 4.89L10.5 2.52L13.5 2.52L14.06 4.89L15.56 5.52L17.64 4.23L19.77 6.36L18.48 8.44ZM15 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0z",
        pad: "M7.5 7h9A4.5 4.5 0 0 1 21 11.5v1.8a3.7 3.7 0 0 1-6.7 2.2L13.3 14h-2.6l-1 1.5A3.7 3.7 0 0 1 3 13.3v-1.8A4.5 4.5 0 0 1 7.5 7zM8 9.8v3.4M6.3 11.5h3.4M15.5 10.5h.01M17.5 12.5h.01",
        check: "M5 12.5l4.5 4.5L19 7.5",
        sort: "M4 7h16M7 12h10M10 17h4",
        all: "M4.5 4.5h6v6h-6zM13.5 4.5h6v6h-6zM4.5 13.5h6v6h-6zM13.5 13.5h6v6h-6z",
        add: "M12 5v14M5 12h14",
        busy: "M12 4v11M7.5 10.5 12 15l4.5-4.5M5 20h14",
        pause: "M9 6v12M15 6v12",
        bad: "M12 7v6M12 17h.01M12 3a9 9 0 1 1 0 18a9 9 0 1 1 0-18z",
        // The buttons that aren't letters: the Menu/Options button's lines
        // and a PlayStation pad's symbols.
        menu: "M5 7h14M5 12h14M5 17h14",
        cross: "M7 7l10 10M17 7L7 17",
        circle: "M12 5a7 7 0 1 1 0 14a7 7 0 1 1 0-14z",
        square: "M6 6h12v12H6z",
        triangle: "M12 5l7.5 13h-15z"
    })

    // A badge's colour by name (console.py's tile()).
    function tone(t) {
        return t === "sky" ? sky : t === "coral" ? coral : t === "muted" ? muted : text
    }
}
