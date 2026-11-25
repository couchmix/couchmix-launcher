// The launcher's window. backend (couchmix_launcher/backend.py) says what
// to show and handles every press; these files only draw it and animate
// between states. look is "content" (the screens: home, with a game
// suspended or not, All games, Game info, ...), "launching" (a game that's
// slow to start) or "clear" (nothing: a game is starting or in front).
// frozen is true while a game is in front: every animation stops, and
// Behaviors jump straight to their end.
//
// The design is milestone 014's (docs/design/): graphite and signal orange,
// light or dark (Theme.qml), Figtree, flat.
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
    // The screen is dim or off with nobody using it (milestone 016).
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
    readonly property bool modalOpen: picker.visible || dialog.visible || power.visible || itchModal.visible
    readonly property bool menuPrototype: backend.home.prototype === true
    readonly property bool shelfHome: menuPrototype && screen === "home" && !profilePage
    readonly property bool browsePage: shelfHome || ["shelves", "search", "connections"].includes(root.screen)
    readonly property bool profilePage: screen === "home" && (backend.pmenu.rows || []).length > 0
    readonly property string tabFocus: backend.header.tabFocus || ""

    readonly property int fade: Theme.fade  // Fader.qml's
    readonly property color ground: Theme.ground  // what test_settings_ui reads
    function coverTexture(filename) {
        return filename ? "../assets/covers/" + (Theme.light ? "light/" : "dark/") + filename : ""
    }

    readonly property string gameArt: look === "launching" ? ((backend.launch.cover || {}).backdrop || "")
                                      : screen === "game" ? ((backend.page.cover || {}).backdrop || "")
                                      : screen === "home" && !profilePage && !menuPrototype ? (backend.home.backdrop || "") : ""
    readonly property url glassTexture: Qt.resolvedUrl(gameArt ? "../assets/covers/glass/" + gameArt
                                                               : "../assets/room/glass/" + Theme.roomScene + ".jpg")

    // Keep the night room’s moon above the avatar.
    readonly property real roomZoom: Theme.roomScene === "late-night" ? 1.075 : 1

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
            readonly property bool onHome: root.screens && root.screen === "home" && !root.profilePage && !root.menuPrototype
            visible: !root.gameArt
            source: visible ? "../assets/room/" + (onHome ? "home/" : "menu/") + Theme.roomScene + ".jpg" : ""
            fillMode: Image.PreserveAspectCrop
            // Give every pane the same surrounding exposure as the main tabs.
            opacity: onHome ? (Theme.light ? 0.61 : 0.57) : (Theme.light ? 0.46 : 0.36)
        }

        // Home animates between covers. Launch and Game info show the cover
        // belonging to their own record, even when opened from All games.
        Image {
            objectName: "gameBackdrop"
            anchors.fill: parent
            visible: root.gameArt !== "" && (root.look === "launching" || root.screen === "game")
            source: visible ? root.coverTexture(root.gameArt) : ""
            fillMode: Image.PreserveAspectCrop
        }
    }

    Item {
        id: content
        enabled: !root.modalOpen
        anchors.fill: parent
        visible: root.screens

        Item {
            id: backdrop
            anchors.fill: parent
            visible: home.visible
            clip: true
            opacity: home.opacity

            Repeater {
                model: backend.rowTiles

                Image {
                    required property int index
                    required property var model
                    readonly property bool selected: index === home.sel
                    readonly property bool moving: home.animate && (selected || opacity > 0)
                    // Park each jacket on the side it will enter from. A reversal
                    // retargets the same animation from its current position.
                    property real offset: Math.sign(index - home.sel)
                    width: backdrop.width
                    height: backdrop.height
                    opacity: selected ? 1 : 0
                    visible: opacity > 0
                    source: (selected || visible) && model.cover && model.cover.backdrop
                            ? root.coverTexture(model.cover.backdrop)
                            : ""
                    fillMode: Image.PreserveAspectCrop
                    x: width * 0.028 * offset
                    scale: 1 + 0.07 * Math.abs(offset)

                    Behavior on opacity {
                        enabled: home.animate
                        NumberAnimation {
                            id: fadeArt
                            duration: 370
                            easing.type: Easing.InOutSine
                            onRunningChanged: backend.anim("backdrop", running)
                        }
                    }
                    Behavior on offset {
                        enabled: moving
                        NumberAnimation {
                            id: drift
                            duration: 460
                            easing.type: Easing.OutCubic
                            onRunningChanged: backend.anim("backdrop", running)
                        }
                    }
                    Component.onDestruction: {
                        if (fadeArt.running)
                            backend.anim("backdrop", false)
                        if (drift.running)
                            backend.anim("backdrop", false)
                    }
                    Connections {
                        target: home
                        function onAnimateChanged() {
                            if (!home.animate) {
                                fadeArt.complete()
                                drift.complete()
                            }
                        }
                    }
                }
            }
        }

        // Under home's scrim when its Options menu is open.
        TopBar {
            id: bar
            objectName: "topBar"
            visible: root.browsePage || root.screen === "home" || root.screen === "all"
                     || root.screen === "game" || root.screen === "add"
                     || root.screen === "pairing" || root.screen === "settings"
                     || root.screen === "order" || root.screen === "padtest"
                     || root.screen === "profile" || root.screen === "whos"
                     || root.screen === "wifipass" || root.screen === "wifijoin"
                     || root.screen === "setupwifi" || root.screen === "setuptv"
                     || root.screen === "devmode" || root.screen === "itch"
                     || root.screen === "itchauth" || root.screen === "catalog"
                     || root.screen === "landrop" || root.screen === "gog"
                     || root.screen === "streaming" || root.screen === "consolepair"
                     || root.screen === "moonlight_pair" || root.screen === "moonlight_browse"
            heading: root.screen === "search" ? "Search" : root.menuPrototype && !root.profilePage && (root.screen === "home" || root.screen === "shelves" || root.screen === "connections") ? "Home" : root.profilePage ? "Profile" : root.screen === "settings" ? "Settings"
                     : root.screen === "home" || root.screen === "all" ? "Library" : ""
            focused: root.modalOpen ? "" : root.tabFocus
            buttons: root.screen !== "whos"
        }

        MainPaneGlass {
            id: paneGlass
            objectName: "mainPaneGlass"
            pane: browseLoader.item ? browseLoader.item.surfaceItem : root.profilePage ? profiles.surfaceItem : root.screen === "all" ? library.surfaceItem
                  : root.screen === "settings" ? settings.surfaceItem : null
        }
        Home { id: home; anchors.fill: parent; active: root.screen === "home" && !root.profilePage && !root.menuPrototype }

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
        AddGame { anchors.fill: parent; active: root.screen === "add" }
        Pairing { anchors.fill: parent; active: root.screen === "pairing" }
        Order { anchors.fill: parent; active: root.screen === "order" }
        PadTest { anchors.fill: parent; active: root.screen === "padtest" }
        WhosPlaying { anchors.fill: parent; active: root.screen === "whos" }
        ProfileForm { anchors.fill: parent; active: root.screen === "profile" }
        // Milestone 018: Wi-Fi, and the first-time setup's own steps.
        WifiPassword { anchors.fill: parent; active: root.screen === "wifipass" }
        WifiJoin { anchors.fill: parent; active: root.screen === "wifijoin" }
        SetupWifi { anchors.fill: parent; active: root.screen === "setupwifi" }
        SetupTv { anchors.fill: parent; active: root.screen === "setuptv" }
        // Milestone 020: developer mode, from Settings > About.
        DevMode { anchors.fill: parent; active: root.screen === "devmode" }
        // Milestone 022: itch.io browse and QR account linking.
        ItchBrowse { anchors.fill: parent; active: root.screen === "itch" }
        ItchAuth { anchors.fill: parent; active: root.screen === "itchauth" }
        // Milestone 023: Moonlight PC streaming pair & browse screens.
        MoonlightPair { anchors.fill: parent; active: root.screen === "moonlight_pair" }
        MoonlightBrowse { anchors.fill: parent; active: root.screen === "moonlight_browse" }
        // Milestone 024: catalog browser and QR LAN Drop.
        CatalogBrowse { anchors.fill: parent; active: root.screen === "catalog" }
        LanDrop { anchors.fill: parent; active: root.screen === "landrop" }
        // Milestone 025: GOG native recipes, Streaming Hub, and PlayStation pairing.
        GogBrowse { anchors.fill: parent; active: root.screen === "gog" }
        StreamingBrowse { anchors.fill: parent; active: root.screen === "streaming" }
        ConsolePair { anchors.fill: parent; active: root.screen === "consolepair" }

        // Over the scrim: the Options menu's hints are its own.
        Hints {
            objectName: "hints"
            anchors.right: parent.right
            anchors.rightMargin: 120 * root.u
            y: parent.height - (48 + 56) * root.u
            // A dialog, the TV mode picker and the itch modal draw their own, over their scrim.
            visible: !root.shelfHome && root.screen !== "shelves"
                     && backend.dialog.kind === undefined && backend.picker.rows === undefined && !itchModal.shown
            hints: backend.hints
        }
    }

    Launching {
        anchors.fill: parent
        shown: root.look === "launching"
    }

    // The TV's modes, over Settings (under a dialog: the Keep question
    // follows a choice, once the picker has closed).
    Picker {
        id: picker
        anchors.fill: parent
        shown: root.screens
    }

    Dialog {
        id: dialog
        anchors.fill: parent
        shown: root.screens && backend.dialog.kind !== undefined
    }

    ItchModal {
        id: itchModal
        anchors.fill: parent
        shown: root.screens && (backend.itchModal.kind || "") !== ""
    }

    // The power menu, and the screen while the console restarts or shuts
    // down.
    Power {
        id: power
        anchors.fill: parent
        shown: root.screens
    }

    Toast {
        leftLimit: bar.visible && bar.buttons && !bar.step ? bar.navRight + 20 * root.u : 0
        rightLimit: bar.visible && !bar.step ? bar.clockLeft - 20 * root.u : root.width
        shown: root.screens
    }

    AchievementToast {
        shown: root.screens
    }

    // The screen dimming with nobody using it, then going black before
    // couchmix-system turns the output off (milestone 016): a veil over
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
        opacity: level === "dim" ? 0.7 : level === "off" ? 1 : 0
        Behavior on opacity {
            NumberAnimation {
                duration: veil.level === "dim" ? 800 : veil.level === "off" ? 400 : 150
                easing.type: Easing.InOutQuad
                onRunningChanged: backend.anim("sleep", running)
            }
        }
    }
}
