// Slice B's screens. backend (couchmix_launcher_b.py) owns the sockets and
// says what to show: look is "content" (library, a game page or the URL
// keyboard), "menu" (Home over the paused game) or "clear" (nothing, while
// a game is starting or in front). frozen pauses every animation.
import QtQuick

Item {
    id: root
    width: 1920
    height: 1080

    readonly property real u: height / 1080
    readonly property bool frozen: backend.frozen
    readonly property string look: backend.look
    property string screen: "library"  // library | page | keyboard

    readonly property color cBg: "#12141c"
    readonly property color cFg: "#ebebf0"
    readonly property color cDim: "#8a8fa0"
    readonly property color cAccent: "#ffc440"
    readonly property color cPanel: "#242836"
    readonly property color cPanelHi: "#343a50"
    readonly property color cOk: "#78d28c"
    readonly property color cBusy: "#6eafff"
    readonly property color cBad: "#ff6e5a"
    readonly property string sans: "DejaVu Sans"
    readonly property string mono: "DejaVu Sans Mono"

    function tone(t) {
        return t === "ok" ? cOk : t === "busy" ? cBusy : t === "bad" ? cBad : cDim
    }

    function setScreen(s) {
        if (s === screen)
            return
        if (screen === "keyboard")
            backend.kbLeave()
        screen = s
        backend.screenShown(s)
    }

    function dispatch(a) {
        if (look === "menu")
            home.press(a)
        else if (look !== "content")
            return
        else if (screen === "library")
            library.press(a)
        else if (screen === "page")
            page.press(a)
        else
            keyboard.press(a)
    }

    Connections {
        target: backend
        function onAction(a) { root.dispatch(a) }
        function onToast(text) { toast.show(text) }
        function onShowPage() { page.reset(); root.setScreen("page") }
        function onShowLibrary() { root.setScreen("library") }
    }

    Item {
        id: content
        anchors.fill: parent
        visible: root.look === "content"

        Rectangle {
            anchors.fill: parent
            color: root.cBg
        }

        Attract {
            anchors.fill: parent
            u: root.u
            running: content.visible && root.screen === "library" && !root.frozen
        }

        Library {
            id: library
            anchors.fill: parent
            active: root.screen === "library"
        }

        GamePage {
            id: page
            anchors.fill: parent
            active: root.screen === "page"
        }

        KeyboardScreen {
            id: keyboard
            anchors.fill: parent
            active: root.screen === "keyboard"
        }
    }

    HomeMenu {
        id: home
        anchors.fill: parent
        shown: root.look === "menu"
    }

    Toast {
        id: toast
        visible: root.look !== "clear" && opacity > 0
    }
}
