// The room scene determines the palette handed over by backend.theme.
pragma Singleton
import QtQuick

QtObject {
    readonly property var v: backend.theme
    readonly property string roomScene: v.scene
    readonly property bool light: v.light === true
    readonly property color ground: v.ground  // the background
    readonly property color raised: v.raised  // panels, a step from the ground
    readonly property color raised2: v.raised2  // a panel's focused row, the avatar
    readonly property color glassRow: light ? Qt.alpha(raised, 0.58) : "#dc414a5d"
    readonly property color focusTint: v.focusTint
    readonly property color focusText: v.focusText
    readonly property color focusDetail: v.focusDetail
    readonly property color focusWarning: v.focusWarning
    readonly property color text: v.text
    readonly property color muted: v.muted
    readonly property color ring: v.ring  // focus: the accent, deepened to hold 3:1
    readonly property color accent: v.accent
    readonly property color onAccent: v.onAccent
    readonly property color sky: v.sky  // downloading
    readonly property color coral: v.coral  // can't be played, failed
    // Fitted against the neutral panels in theme.py.
    readonly property color coralOnPanel: v.coralOnPanel
    readonly property color scrim: v.scrim  // behind a menu: translucent charcoal
    readonly property string sans: "Figtree"  // launcher/fonts, loaded by app.py
    // The mockups' three weights, 500, 600 and 700, each drawn a step
    // heavier. The approved shots are Chrome on macOS, whose font
    // smoothing thickens every stem (light on dark the most); FreeType
    // here doesn't, and at the CSS's weights the words had 80-90% of the
    // mockups' ink (milestone 014's review). A step up: 100-102% in light,
    // 91-97% in dark (drive.py design weighs it). The CSS's own weights
    // need Figtree-Medium.ttf back in fonts/.
    readonly property int medium: Font.DemiBold
    readonly property int semibold: Font.Bold
    readonly property int bold: Font.ExtraBold
    readonly property int quick: 150  // focus moves
    readonly property int fade: 180  // screens

    // The mockups' stroke icons, 24 by 24 SVG paths (Icon.qml draws them).
    readonly property var icons: ({
        search: "M20.5 20.5l-6-6M16 10a6 6 0 1 1-12 0a6 6 0 1 1 12 0",
        cast: "M3 8V5h18v14h-8M3 12a7 7 0 0 1 7 7M3 16a3 3 0 0 1 3 3",
        gear: "M19.11 9.94L21.48 10.5L21.48 13.5L19.11 14.06L18.48 15.56L19.77 17.64L17.64 19.77L15.56 18.48L14.06 19.11L13.5 21.48L10.5 21.48L9.94 19.11L8.44 18.48L6.36 19.77L4.23 17.64L5.52 15.56L4.89 14.06L2.52 13.5L2.52 10.5L4.89 9.94L5.52 8.44L4.23 6.36L6.36 4.23L8.44 5.52L9.94 4.89L10.5 2.52L13.5 2.52L14.06 4.89L15.56 5.52L17.64 4.23L19.77 6.36L18.48 8.44ZM15 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0z",
        pad: "M7.5 7h9A4.5 4.5 0 0 1 21 11.5v1.8a3.7 3.7 0 0 1-6.7 2.2L13.3 14h-2.6l-1 1.5A3.7 3.7 0 0 1 3 13.3v-1.8A4.5 4.5 0 0 1 7.5 7zM8 9.8v3.4M6.3 11.5h3.4M15.5 10.5h.01M17.5 12.5h.01",
        check: "M5 12.5l4.5 4.5L19 7.5",
        sort: "M4 7h16M7 12h10M10 17h4",
        all: "M4.5 4.5h6v6h-6zM13.5 4.5h6v6h-6zM4.5 13.5h6v6h-6zM13.5 13.5h6v6h-6z",
        add: "M12 5v14M5 12h14",
        // Edit profile: a pencil.
        edit: "M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4",
        busy: "M12 4v11M7.5 10.5 12 15l4.5-4.5M5 20h14",
        pause: "M9 6v12M15 6v12",
        bad: "M12 7v6M12 17h.01M12 3a9 9 0 1 1 0 18a9 9 0 1 1 0-18z",
        // Change player order: a list, and an arrow down its side.
        order: "M4 7h10M4 12h10M4 17h10M19 5v13M16 15l3 3 3-3",
        // A row that opens a list to choose from (the TV mode).
        chevron: "M9 5.5l6.5 6.5-6.5 6.5",
        // A d-pad key on the controller test (turned for each direction).
        arrow: "M6 14.5 12 8.5l6 6",
        // The buttons that aren't letters: the Menu/Options button's lines
        // and a PlayStation pad's symbols.
        home: "M3 10.5L12 3l9 7.5M5.5 9v11h5v-6h3v6h5V9",
        menu: "M5 7h14M5 12h14M5 17h14",
        cross: "M7 7l10 10M17 7L7 17",
        circle: "M12 5a7 7 0 1 1 0 14a7 7 0 1 1 0-14z",
        square: "M6 6h12v12H6z",
        triangle: "M12 5l7.5 13h-15z",
        // A network's signal (milestone 018): a dot and up to three arcs,
        // one more for each bar; wifi4 is the whole fan, drawn faintly
        // under the bars a network has.
        wifi1: "M12 19.5h.01",
        wifi2: "M12 19.5h.01M9.17 16.17a4 4 0 0 1 5.66 0",
        wifi3: "M12 19.5h.01M9.17 16.17a4 4 0 0 1 5.66 0M6.34 13.34a8 8 0 0 1 11.32 0",
        wifi4: "M12 19.5h.01M9.17 16.17a4 4 0 0 1 5.66 0M6.34 13.34a8 8 0 0 1 11.32 0M3.51 10.51a12 12 0 0 1 16.98 0",
        // A secured network.
        lock: "M8 11V8.5a4 4 0 0 1 8 0V11M6 11h12v9H6z",
        // A network cable's socket.
        ethernet: "M4 6h16v12H4zM8.5 18v-3h7v3M8 9v2M11 9v2M13 9v2M16 9v2"
    })

    // How wide to make a wrapping text so it takes no more lines than it
    // must at most px wide, its lines as even as wrapping at the spaces
    // allows: no word left alone on the last (the mockups' CSS has
    // text-wrap: balance). fm is a FontMetrics in the text's font.
    function balanced(text, most, fm) {
        var total = fm.advanceWidth(text)
        if (total <= most)
            return Math.ceil(total) + 1
        var lines = Math.ceil(total / most)
        var space = fm.advanceWidth(" ")
        var words = text.split(" ").map(function (w) { return fm.advanceWidth(w) })
        for (var w = total / lines; w < most; w += 4) {
            var n = 1, line = 0
            for (var i = 0; i < words.length; i++) {
                var next = line === 0 ? words[i] : line + space + words[i]
                if (next > w && line > 0) {
                    n++
                    line = words[i]
                } else {
                    line = next
                }
            }
            if (n <= lines)
                return Math.min(most, Math.ceil(w) + 2)
        }
        return most
    }

    // A badge's colour by name (console.py's tile()).
    function tone(t) {
        return t === "sky" ? sky : t === "coral" ? coral : t === "muted" ? muted : text
    }
}
