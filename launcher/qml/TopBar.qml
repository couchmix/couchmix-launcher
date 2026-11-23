// The top bar: the wordmark at left; the time, the profile's avatar and the
// Settings gear at right. Nothing else. Up from home's row focuses the
// avatar or the gear (backend.home.bar), which then get the ring the menus'
// rows have: their own fill, a gap of ground, the accent. The avatar is the
// active profile's (milestone 017): its illustration and a small colour pip. Who's playing
// has neither button: nobody's playing yet. In the first-time setup
// (milestone 018) "Step 2 of 4" stands where the time and buttons are.
import QtQuick

Item {
    id: bar
    property string focused: ""  // "avatar", "gear" or ""
    property bool buttons: true
    readonly property string step: backend.header.step || ""
    // The console's time zone: the clock is drawn again as soon as it
    // changes (Qt reads /etc/localtime afresh), not at the next minute.
    readonly property string zone: backend.header.zone || ""
    readonly property real u: root.u

    property int localHour: 0
    function sceneForHour(hour) {
        if (hour < 5 || hour >= 21) return "late-night"
        if (hour < 9) return "dawn"
        if (hour < 16) return "midday"
        if (hour < 19) return "golden-hour"
        return "dusk"
    }
    readonly property string roomScene: backend.header.background || sceneForHour(localHour)

    onZoneChanged: clock.tick()

    x: 120 * u
    y: 56 * u
    width: parent.width - 240 * u
    height: 64 * u

    // The user's wordmark (docs/brand): dark on light, white on dark, drawn
    // from its outlines at the size it's shown (brand.py).
    Image {
        objectName: "wordmark"
        anchors.verticalCenter: parent.verticalCenter
        width: 227 * bar.u
        height: 40 * bar.u
        sourceSize: Qt.size(Math.round(width), Math.round(height))
        source: "image://brand/" + (Theme.light ? "couchmix-wordmark.svg" : "couchmix-wordmark-white.svg")
    }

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

    Row {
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
                bar.localHour = Number(Qt.formatTime(now, "HH"))
                text = Qt.formatTime(now, "h:mm AP")
                // Wake again at the next minute, not before.
                minute.interval = 60000 - (now.getSeconds() * 1000 + now.getMilliseconds()) + 50
            }

            Component.onCompleted: tick()
            // Not while a game is in front, or the screen sleeps: nothing
            // is drawn then, and nothing should wake.
            Timer {
                id: minute
                running: bar.visible && !root.frozen && !root.asleep
                repeat: true  // a new interval each time: to the next minute
                onTriggered: clock.tick()
                onRunningChanged: if (running) clock.tick()
            }
        }

        FocusRing {
            objectName: "avatar"
            visible: bar.buttons
            on: bar.focused === "avatar"
            fill: backend.header.art ? "transparent" : Theme.raised2
            Avatar {
                objectName: "headerAvatar"
                anchors.fill: parent
                art: backend.header.art || ""
                fill: backend.header.fill || Theme.raised2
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

        FocusRing {
            objectName: "gear"
            visible: bar.buttons
            on: bar.focused === "gear"
            fill: on ? Theme.raised2 : "transparent"
            Icon {
                anchors.centerIn: parent
                width: 40 * bar.u
                height: width
                path: Theme.icons.gear
                color: Theme.text
                stroke: 1.6
            }
        }
    }

    // A 56 px round button, ringed when focused.
    component FocusRing: Item {
        id: btn
        property bool on
        property color fill
        default property alias content: face.data
        anchors.verticalCenter: parent.verticalCenter
        width: 56 * bar.u
        height: width

        Rectangle {
            visible: btn.on
            anchors.centerIn: parent
            width: parent.width + 22 * bar.u
            height: width
            radius: width / 2
            color: "transparent"
            border.width: 6 * bar.u
            border.color: Theme.ring
        }
        Rectangle {
            id: face
            anchors.fill: parent
            radius: width / 2
            color: btn.fill
        }
    }
}
