// The launcher's window. backend (couchmix_launcher/backend.py) says what
// to show and handles every press; these files only draw it and animate
// between states. look is "content" (the screens: home, with a game
// suspended or not, All games, Game info, ...), "launching" (a game that's
// slow to start) or "clear" (nothing: a game is starting or in front).
// frozen is true while a game is in front: every animation stops, and
// Behaviors jump straight to their end.
//
// Graphite and signal orange, light or dark (Theme.qml), Figtree, glass.
import QtQuick

Item {
    id: root
    width: 1920
    height: 1080

    // Laid out for 1920x1080, and scaled to whatever mode the TV is in; a
    // narrower shape than 16:9 scales by its width.
    readonly property real u: Math.min(height / 1080, width / 1920)
    readonly property real pageMargin: 120 * u
    readonly property real pagePaneTop: (shelfHome || screen === "shelves" ? 112 : 160) * u
    property real focusPulseAmount: 0.045
    readonly property bool frozen: backend.frozen
    readonly property string look: backend.look
    readonly property string screen: backend.screen
    // The screen is dim or off with nobody using it.
    readonly property bool asleep: backend.sleep !== "awake"
    // Content is on screen and may animate. Not while it sleeps: the
    // window freezes once the veil is down, and a render-thread animator
    // (the pairing screen's spinner) only stops at a sync, which a frozen
    // window never has, so it would go on drawing behind the veil. Stopped
    // as the veil comes down, it's still by the freeze.
    readonly property bool live: look === "content" && !frozen && !asleep
    // Something to choose is on screen: dialogs, the power menu and toasts
    // go only over it.
    readonly property bool screens: look === "content"
    readonly property bool interactive: screens || look === "quickmenu"
    readonly property bool modalOpen: picker.visible || dialog.visible || power.visible
    readonly property bool shelfHome: screen === "home" && !profilePage
    readonly property bool browsePage: shelfHome || ["shelves", "search"].includes(root.screen)
    readonly property bool profilePage: screen === "home" && (backend.pmenu.rows || []).length > 0
    readonly property string tabFocus: backend.header.tabFocus || ""

    readonly property int fade: Theme.fade  // Fader.qml's
    readonly property color ground: Theme.ground  // what test_settings_ui reads
    readonly property url glassTexture: Qt.resolvedUrl("../assets/room/glass/" + Theme.roomScene + ".jpg")

    // Keep the night room’s moon above the avatar.
    readonly property real roomZoom: Theme.roomScene === "late-night" ? 1.075 : 1

    Rectangle {
        objectName: "steamBackdrop"
        anchors.fill: parent
        visible: root.look === "clear" && backend.steamBackdrop
        color: "#000000"
    }

    Item {
        anchors.fill: parent
        visible: root.screens || root.look === "launching"

        Rectangle {
            anchors.fill: parent
            color: Theme.ground
        }

        Image {
            id: roomFallback
            objectName: "roomFallback"
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            width: parent.width * root.roomZoom
            height: parent.height * root.roomZoom
            source: "../assets/room/menu/" + Theme.roomScene + ".jpg"
            fillMode: Image.PreserveAspectCrop
            // Give every pane the same surrounding exposure as the main tabs.
            opacity: Theme.light ? 0.46 : 0.36
        }
    }

    Item {
        id: content
        enabled: !root.modalOpen
        anchors.fill: parent
        visible: root.screens

        TopBar {
            id: bar
            objectName: "topBar"
            heading: root.screen === "search" ? "Search" : root.browsePage ? "Home" : root.profilePage ? "Profile" : root.screen === "settings" ? "Settings"
                     : root.screen === "all" ? "Library" : ""
            focused: root.modalOpen ? "" : root.tabFocus
            buttons: root.screen !== "whos"
        }

        MainPaneGlass {
            id: paneGlass
            objectName: "mainPaneGlass"
            pane: browseLoader.item ? browseLoader.item.surfaceItem : root.profilePage ? profiles.surfaceItem : root.screen === "all" ? library.surfaceItem
                  : root.screen === "settings" ? settings.surfaceItem : null
        }

        // Reveal the incoming content at its final size as the glass grows.
        Item {
            width: content.width
            height: clip ? paneGlass.y + paneGlass.height : content.height
            clip: paneGlass.resizing && !root.modalOpen && !library.menuOpen
            AllGames { id: library; width: parent.width; height: content.height; active: root.screen === "all" }
            Settings { id: settings; width: parent.width; height: content.height; active: root.screen === "settings" }
            ProfileMenu { id: profiles; width: parent.width; height: content.height; active: root.profilePage }
        }
        Loader {
            id: browseLoader
            anchors.fill: parent
            active: root.browsePage
            sourceComponent: Component { BrowseShelves {} }
        }
        GamePage { anchors.fill: parent; active: root.screen === "game" }
        InstallDisk { anchors.fill: parent; active: root.screen === "install" }
        SetupSteam { anchors.fill: parent; active: root.screen === "setupsteam" }
        Pairing { anchors.fill: parent; active: root.screen === "pairing" }
        Order { anchors.fill: parent; active: root.screen === "order" }
        PadTest { anchors.fill: parent; active: root.screen === "padtest" }
        WhosPlaying { anchors.fill: parent; active: root.screen === "whos" }
        ProfileForm { anchors.fill: parent; active: root.screen === "profile" }
        // Wi-Fi, and the first-time setup's own steps.
        WifiPassword { anchors.fill: parent; active: root.screen === "wifipass" }
        WifiJoin { anchors.fill: parent; active: root.screen === "wifijoin" }
        SetupWifi { anchors.fill: parent; active: root.screen === "setupwifi" }
        SetupTv { anchors.fill: parent; active: root.screen === "setuptv" }
        // Developer mode, from Settings > About.
        DevMode { anchors.fill: parent; active: root.screen === "devmode" }
    }

    Launching {
        anchors.fill: parent
        shown: root.look === "launching"
    }

    QuickMenu { anchors.fill: parent; visible: root.look === "quickmenu" }

    // The TV's modes over Settings, or a game's add-ons over Game info
    // (under a dialog: the Keep question follows a choice, once the picker
    // has closed).
    Picker {
        id: picker
        anchors.fill: parent
        shown: root.interactive
    }

    Dialog {
        id: dialog
        anchors.fill: parent
        shown: root.interactive && backend.dialog.kind !== undefined
    }

    // The power menu, and the screen while the console restarts or shuts
    // down.
    Power {
        id: power
        anchors.fill: parent
        shown: root.interactive
    }

    Toast {
        leftLimit: root.screens && bar.visible && bar.buttons && !bar.step ? bar.navRight + 20 * root.u : 0
        rightLimit: root.screens && bar.visible && !bar.step ? bar.clockLeft - 20 * root.u : root.width
        shown: root.interactive
    }

    // The screen dimming with nobody using it, then going black before
    // couchmix-system turns the output off: a veil over
    // everything, faded in (SLEEP_FADE_MS in backend.py), and quickly out
    // on the press that wakes it. Once it's at its end the window freezes,
    // and nothing more is drawn until then.
    Rectangle {
        id: veil
        objectName: "veil"
        readonly property string level: backend.sleep
        anchors.fill: parent
        color: "black"
        visible: opacity > 0
        opacity: 0
        Component.onCompleted: if (level !== "awake") opacity = level === "dim" ? 0.7 : 1
        onLevelChanged: {
            // Set duration before starting: a Behavior bound to level reads
            // the previous level's duration when opacity updates first.
            veilFade.stop()
            const target = level === "dim" ? 0.7 : level === "off" ? 1 : 0
            if (opacity === target)
                return
            veilFade.duration = level === "dim" ? 800 : level === "off" ? 400 : 150
            veilFade.to = target
            veilFade.start()
        }
        NumberAnimation {
            id: veilFade
            target: veil
            property: "opacity"
            easing.type: Easing.InOutQuad
            onRunningChanged: backend.anim("sleep", running)
            Component.onDestruction: if (running) backend.anim("sleep", false)
        }
    }
}
