// The header holds the clock, avatar, library shortcut and settings.
// Up from Home focuses Library. The avatar is the
// active profile's (milestone 017): its illustration. Who's playing
// hides the buttons: nobody's playing yet. In the first-time setup
// (milestone 018) "Step 2 of 4" stands where the time and buttons are.
import QtQuick

Item {
    id: bar
    property string focused: ""  // "avatar", "library", "gear" or ""
    property bool buttons: true
    readonly property string step: backend.header.step || ""
    // The console's time zone: the clock is drawn again as soon as it
    // changes (Qt reads /etc/localtime afresh), not at the next minute.
    readonly property string zone: backend.header.zone || ""
    readonly property real u: root.u

    readonly property real controlsLeft: x + controls.x
    // Transfer one label's worth of space between the two right-hand buttons.
    readonly property bool motion: visible && root.live
    property real rightExpansion: focused === "avatar" || focused === "gear" ? 1 : 0
    property real gearShare: 0
    onFocusedChanged: {
        if (focused === "avatar" || focused === "gear")
            gearShare = focused === "gear" ? 1 : 0
    }
    Behavior on gearShare { NavSlide {} }
    Behavior on rightExpansion { NavSlide {} }
    component NavSlide: NumberAnimation {
        duration: bar.motion ? 180 : 0
        easing.type: Easing.InOutCubic
    }

    onZoneChanged: clock.tick()

    x: root.pageMargin
    y: (buttons && step === "" ? 34 : 56) * u
    width: parent.width - 2 * root.pageMargin
    height: 64 * u

    Text {
        objectName: "setupStep"
        visible: bar.step !== ""
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        textFormat: Text.PlainText
        text: bar.step
        color: Theme.muted
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 28 * bar.u
    }

    HeaderButton {
        id: libraryButton
        visible: bar.buttons && bar.step === ""
        objectName: "library"
        on: bar.focused === "library"
        title: "Library"
        property real reveal: on ? 1 : 0
        Behavior on reveal { NavSlide {} }
        expansion: reveal
        // The grid path spans 15 of its 24 units, plus the centered stroke.
        x: (40 * bar.u * (15 + 1.6) / 24 - 56 * bar.u) / 2
        path: Theme.icons.all
        Accessible.name: "Game library"
    }

    Row {
        id: controls
        visible: bar.step === ""
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        spacing: 28 * bar.u

        Text {
            id: clock
            objectName: "clock"
            // Reserve the wider label while focus moves between the two buttons.
            rightPadding: bar.rightExpansion
                * Math.max(playerButton.extraWidth, settingsButton.extraWidth)
                - playerButton.extraWidth * playerButton.expansion
                - settingsButton.extraWidth * settingsButton.expansion
            anchors.verticalCenter: parent.verticalCenter
            textFormat: Text.PlainText
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * bar.u

            function tick() {
                const now = new Date()
                backend.setLocalHour(Number(Qt.formatTime(now, "HH")))
                text = Qt.formatTime(now, "h:mm AP")
                // Wake again at the next minute, not before.
                minute.interval = 60000 - (now.getSeconds() * 1000 + now.getMilliseconds()) + 50
            }

            Component.onCompleted: tick()
            // Not while a game is in front, or the screen sleeps: nothing
            // is drawn then, and nothing should wake.
            Timer {
                id: minute
                running: (root.screens || root.look === "launching") && !root.frozen && !root.asleep
                repeat: true  // a new interval each time: to the next minute
                onTriggered: clock.tick()
                onRunningChanged: if (running) clock.tick()
            }
        }

        HeaderButton {
            id: playerButton
            objectName: "avatar"
            visible: bar.buttons
            on: bar.focused === "avatar"
            title: "Profile"
            expansion: bar.rightExpansion * (1 - bar.gearShare)
            avatar: true
        }

        HeaderButton {
            id: settingsButton
            objectName: "gear"
            on: bar.focused === "gear"
            title: "Settings"
            expansion: bar.rightExpansion * bar.gearShare
            path: Theme.icons.gear
        }
    }

    component HeaderButton: Item {
        id: btn
        required property string title
        required property bool on
        required property real expansion
        property string path: ""
        property bool avatar: false
        visible: bar.buttons
        Accessible.role: Accessible.Button
        Accessible.name: title
        anchors.verticalCenter: parent.verticalCenter
        height: 64 * bar.u
        readonly property real inset: 20 * bar.u
        readonly property real iconInk: (avatar ? 44 : path === Theme.icons.all ? 27.7 : 32) * bar.u
        readonly property real extraWidth: 2 * inset + iconInk + 12 * bar.u
                                           + metrics.tightBoundingRect.width - 56 * bar.u
        width: 56 * bar.u + expansion * extraWidth
        TextMetrics { id: metrics; font: label.font; text: btn.title }

        Rectangle {
            anchors.fill: parent
            radius: height / 2
            color: Theme.focusTint
            opacity: btn.expansion
        }

        Item {
            id: emblem
            x: (btn.inset - (width - btn.iconInk) / 2) * btn.expansion
            anchors.verticalCenter: parent.verticalCenter
            width: (56 - (btn.avatar ? 12 * btn.expansion : 0)) * bar.u
            height: width
            Icon {
                anchors.centerIn: parent
                visible: !btn.avatar
                width: 80 * bar.u
                height: width
                scale: 0.5
                path: btn.path
                stroke: 1.6
                color: btn.expansion > 0.5 ? Theme.focusText : Theme.text
            }
            Loader {
                anchors.fill: parent
                active: btn.avatar
                sourceComponent: Item {
                    Rectangle {
                        anchors.fill: parent
                        visible: !backend.header.art
                        radius: width / 2
                        color: Theme.raised2
                    }
                    Avatar {
                        objectName: "headerAvatar"
                        anchors.fill: parent
                        art: backend.header.art || ""
                    }
                    Text {
                        objectName: "avatarInitial"
                        anchors.centerIn: parent
                        visible: !backend.header.art
                        text: backend.header.initial || ""
                        color: backend.header.ink || Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 28 * bar.u
                    }
                }
            }
        }

        Item {
            x: emblem.x + (emblem.width + btn.iconInk) / 2 + 12 * bar.u
            width: Math.max(0, btn.width - x)
            height: parent.height
            clip: true
            // Reveal the whole word once it fits, including on a mid-slide reversal.
            opacity: Math.max(0, Math.min(1, (width - metrics.tightBoundingRect.width) / btn.inset))
            Text {
                id: label
                x: -metrics.tightBoundingRect.x
                anchors.verticalCenter: parent.verticalCenter
                text: btn.title
                color: Theme.focusText
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 30 * bar.u
            }
        }
    }
}
