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

    HeaderIcon {
        id: libraryButton
        visible: bar.buttons && bar.step === ""
        objectName: "library"
        on: bar.focused === "library"
        // The grid path spans 15 of its 24 units, plus the centered stroke.
        x: (glyph.width * glyph.scale * (15 + glyph.stroke) / 24 - width) / 2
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
                visible: !backend.header.art
                objectName: "avatarInitial"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: backend.header.initial || ""
                color: backend.header.ink || Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 28 * bar.u
            }
        }

        HeaderIcon {
            id: settingsButton
            objectName: "gear"
            on: bar.focused === "gear"
            path: Theme.icons.gear
            Accessible.name: "Settings"
        }
    }

    component HeaderIcon: HeaderButton {
        required property string path
        readonly property alias glyph: symbol
        id: button
        visible: bar.buttons
        Accessible.role: Accessible.Button
        Icon {
            id: symbol
            anchors.centerIn: parent
            width: 80 * bar.u
            height: width
            scale: 0.5
            path: button.path
            color: Theme.text
            stroke: 1.6
        }
    }

    // Keep the layout fixed while the small header icons pulse in place.
    component HeaderButton: Item {
        id: btn
        property bool on
        anchors.verticalCenter: parent.verticalCenter
        width: 56 * bar.u
        height: width

        transform: FocusLift {
            item: btn
            selected: btn.on
            gain: 0.18
            pulseGain: btn.on ? 6 * root.focusPulseAmount : 0
        }
    }
}
