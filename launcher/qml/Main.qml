// The launcher's window. backend (couchmix_launcher/backend.py) says what
// to show and handles every press; these files only draw it and animate
// between states. look is "content" (a screen), "menu" (Home over the
// paused game), "launching" (a game that's slow to start) or "clear"
// (nothing: a game is starting or in front).
// frozen is true while a game is in front: every animation stops, and
// Behaviors jump straight to their end.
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
    // go only over these.
    readonly property bool screens: look === "content" || look === "menu"

    readonly property color cBg: "#12141c"
    readonly property color cBgTop: "#1a1e2b"
    readonly property color cFg: "#ebebf0"
    readonly property color cDim: "#9196a8"
    readonly property color cAccent: "#ffc440"
    readonly property color cPanel: "#242836"
    readonly property color cPanelHi: "#343a50"
    readonly property color cOk: "#78d28c"
    readonly property color cBusy: "#6eafff"
    readonly property color cBad: "#ff6e5a"
    readonly property string sans: "DejaVu Sans"
    readonly property string mono: "DejaVu Sans Mono"
    readonly property int quick: 150
    readonly property int fade: 180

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
            gradient: Gradient {
                GradientStop { position: 0.0; color: root.cBgTop }
                GradientStop { position: 1.0; color: root.cBg }
            }
        }

        Library { anchors.fill: parent; active: root.screen === "library" }
        GamePage { anchors.fill: parent; active: root.screen === "game" }
        AddGame { anchors.fill: parent; active: root.screen === "add" }
        Controllers { anchors.fill: parent; active: root.screen === "controllers" }
        Pairing { anchors.fill: parent; active: root.screen === "pairing" }
        Settings { anchors.fill: parent; active: root.screen === "settings" }

        Hints {
            objectName: "hints"
            anchors.right: parent.right
            anchors.rightMargin: 120 * root.u
            y: parent.height - 76 * root.u
            visible: backend.dialog.kind === undefined  // a dialog has its own A and B
            hints: backend.hints
        }

        NewPad { shown: root.look === "content" }
    }

    HomeMenu {
        anchors.fill: parent
        shown: root.look === "menu"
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
