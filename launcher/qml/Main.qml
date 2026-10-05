// The launcher's window. backend (couchmix_launcher/backend.py) says what
// to show and handles every press; these files only draw it and animate
// between states. look is "content" (the screens: home, with a game
// suspended or not, All games, Game info, ...), "launching" (a game that's
// slow to start) or "clear" (nothing: a game is starting or in front).
// frozen is true while a game is in front: every animation stops, and
// Behaviors jump straight to their end.
//
// The design is milestone 014's (docs/design/): graphite and signal orange,
// light or dark (Theme.qml), Figtree, flat. Home, All games, the top bar,
// the hints and the Options menu are drawn to it; the other screens still
// have the old layout, in the theme's colours (the c* colours below), until
// they're restyled.
import QtQuick

Item {
    id: root
    width: 1920
    height: 1080

    // Laid out for 1920x1080, and scaled to whatever mode the TV is in; a
    // narrower shape than 16:9 scales by its width.
    readonly property real u: Math.min(height / 1080, width / 1920)
    readonly property bool frozen: backend.frozen
    readonly property string look: backend.look
    readonly property string screen: backend.screen
    // Content is on screen and may animate.
    readonly property bool live: look === "content" && !frozen
    // Something to choose is on screen: dialogs, the power menu and toasts
    // go only over it.
    readonly property bool screens: look === "content"

    // The screens not yet restyled read these.
    readonly property color cBg: Theme.ground
    readonly property color cBgTop: Theme.ground
    readonly property color cFg: Theme.text
    readonly property color cDim: Theme.muted
    readonly property color cAccent: Theme.ring
    readonly property color cPanel: Theme.raised
    readonly property color cPanelHi: Theme.raised2
    readonly property color cOk: Theme.light ? "#2E7A47" : "#78D28C"
    readonly property color cBusy: Theme.sky
    readonly property color cBad: Theme.coral
    readonly property string sans: Theme.sans
    readonly property string mono: "DejaVu Sans Mono"
    readonly property int quick: Theme.quick
    readonly property int fade: Theme.fade

    function tone(t) {
        return t === "ok" ? cOk : t === "busy" ? cBusy : t === "bad" ? cBad
             : t === "accent" ? cAccent : cDim
    }

    Item {
        id: content
        anchors.fill: parent
        visible: root.look === "content"

        Rectangle {
            anchors.fill: parent
            color: Theme.ground
        }

        // Under home's scrim when its Options menu is open.
        TopBar {
            objectName: "topBar"
            visible: root.screen === "home" || root.screen === "all"
                     || root.screen === "game" || root.screen === "add"  // Game info, Add a game
            focused: root.screen === "home" ? (backend.home.bar || "") : ""
        }

        Home { anchors.fill: parent; active: root.screen === "home" }
        AllGames { anchors.fill: parent; active: root.screen === "all" }
        GamePage { anchors.fill: parent; active: root.screen === "game" }
        AddGame { anchors.fill: parent; active: root.screen === "add" }
        Controllers { anchors.fill: parent; active: root.screen === "controllers" }
        Pairing { anchors.fill: parent; active: root.screen === "pairing" }
        Settings { anchors.fill: parent; active: root.screen === "settings" }

        // Over the scrim: the Options menu's hints are its own.
        Hints {
            objectName: "hints"
            anchors.right: parent.right
            anchors.rightMargin: 120 * root.u
            y: parent.height - (48 + 56) * root.u
            visible: backend.dialog.kind === undefined  // a dialog has its own A and B
            hints: backend.hints
        }
    }

    Launching {
        anchors.fill: parent
        shown: root.look === "launching"
    }

    Dialog {
        anchors.fill: parent
        shown: root.screens && backend.dialog.kind !== undefined
    }

    // The power menu, and the screen while the console restarts or shuts
    // down.
    Power {
        anchors.fill: parent
        shown: root.screens
    }

    Toast {
        shown: root.screens
    }
}
