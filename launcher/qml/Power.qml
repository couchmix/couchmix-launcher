// The power menu: the Pi's power button, in the library or over the game
// it paused. Restart, Shut down or Cancel (where focus starts), with a
// confirm (Dialog.qml) after the first two. Then, while the console
// restarts or shuts down, a screen over everything that says so.
import QtQuick

Item {
    id: pwr
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.powerScreen
    readonly property bool menu: info.menu === true
    readonly property bool going: info.going === true

    visible: shown && (menu || going)

    Rectangle {
        anchors.fill: parent
        visible: pwr.menu
        color: "#a0000000"
    }

    Rectangle {
        objectName: "powerMenu"
        visible: pwr.menu
        anchors.centerIn: parent
        width: 760 * pwr.u
        height: col.height + 100 * pwr.u
        radius: 24 * pwr.u
        color: root.cPanel
        border.color: root.cAccent
        border.width: 4 * pwr.u

        Column {
            id: col
            x: 60 * pwr.u
            y: 50 * pwr.u
            width: parent.width - 120 * pwr.u
            spacing: 32 * pwr.u

            Text {
                text: pwr.info.title || ""
                color: root.cFg
                font.family: root.sans
                font.pixelSize: 48 * pwr.u
                font.bold: true
            }
            Menu {
                width: parent.width
                labels: pwr.info.items || []
                current: pwr.info.focus || 0
                animate: pwr.visible && root.live
                idle: root.cPanelHi
            }
            Hints {
                anchors.right: parent.right
                hints: pwr.info.hints || []
            }
        }
    }

    Rectangle {
        objectName: "powerGoing"
        anchors.fill: parent
        visible: pwr.going
        color: root.cBg

        Column {
            anchors.centerIn: parent
            spacing: 24 * pwr.u
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                text: pwr.info.title || ""
                color: root.cFg
                font.family: root.sans
                font.pixelSize: 64 * pwr.u
                font.bold: true
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                visible: text !== ""
                text: pwr.info.detail || ""
                color: root.cDim
                font.family: root.sans
                font.pixelSize: 34 * pwr.u
            }
        }
    }
}
