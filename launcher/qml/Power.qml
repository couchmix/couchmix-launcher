// The power menu: the Pi's power button, over home or over the game it
// paused. Restart, Shut down or Cancel (where focus starts), with a
// confirm (Dialog.qml) after the first two. Drawn as the Options menu is
// (OptionsMenu.qml): the screen under the ground's scrim, a raised panel,
// 84 px rows, the focused one ringed; here in the middle, under its
// title. Then, while the console restarts or shuts down, a screen over
// everything that says so.
import QtQuick

Item {
    id: pwr
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.powerScreen
    readonly property bool menu: info.menu === true
    readonly property bool going: info.going === true
    readonly property var items: info.items || []

    visible: shown && (menu || going)

    Rectangle {
        anchors.fill: parent
        visible: pwr.menu
        color: Theme.scrim
    }

    Rectangle {
        objectName: "powerMenu"
        visible: pwr.menu
        anchors.centerIn: parent
        width: 560 * pwr.u
        height: rows.y + rows.height + 16 * pwr.u
        radius: 30 * pwr.u
        color: Theme.raised

        Text {
            objectName: "powerTitle"
            x: 47 * pwr.u  // the rows' words: 16 px of panel, then 31 into the row
            y: (16 + 42) * pwr.u - height / 2
            textFormat: Text.PlainText
            text: pwr.info.title || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 36 * pwr.u
        }

        Column {
            id: rows
            x: 16 * pwr.u
            y: 100 * pwr.u
            spacing: 10 * pwr.u
            Repeater {
                model: pwr.items
                delegate: Ringed {
                    required property int index
                    required property string modelData
                    objectName: "powerRow"
                    width: 528 * pwr.u
                    height: 84 * pwr.u
                    focused: index === (pwr.info.focus || 0)
                    fill: focused ? Theme.raised2 : "transparent"
                    Text {
                        x: 31 * pwr.u
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: parent.modelData
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * pwr.u
                    }
                }
            }
        }
    }

    // Its hints, where every screen has them (Main.qml's say nothing over
    // the menu).
    Hints {
        objectName: "powerHints"
        visible: pwr.menu
        anchors.right: parent.right
        anchors.rightMargin: 120 * pwr.u
        y: parent.height - (48 + 56) * pwr.u
        hints: pwr.info.hints || []
    }

    Rectangle {
        objectName: "powerGoing"
        anchors.fill: parent
        visible: pwr.going
        color: Theme.ground

        Column {
            anchors.centerIn: parent
            spacing: 24 * pwr.u
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                textFormat: Text.PlainText
                text: pwr.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * pwr.u
                font.letterSpacing: -0.64 * pwr.u
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                visible: text !== ""
                textFormat: Text.PlainText
                text: pwr.info.detail || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 32 * pwr.u
            }
        }
    }
}
