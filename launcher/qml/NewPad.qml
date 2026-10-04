// A pad couchmix-bt paired by itself: press A on it to keep it. Not a
// dialog, so nothing dims: every other pad still drives the screen behind
// it, and B on any pad says it isn't ours. It sits just above the button
// hints, and the bar along its foot runs down with the time left.
import QtQuick

Rectangle {
    id: card
    objectName: "newPad"
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.newPad
    readonly property real pad: 40 * u

    visible: shown && info.title !== undefined
    anchors.horizontalCenter: parent.horizontalCenter
    width: 1480 * u  // room for "New controller: Pro Controller." beside the countdown
    height: 184 * u
    y: parent.height - 76 * u - 36 * u - height  // clear of the hints row
    radius: 24 * u
    color: root.cPanel
    border.color: root.cAccent
    border.width: 4 * u
    clip: true

    PadIcon {
        id: icon
        x: card.pad
        anchors.verticalCenter: parent.verticalCenter
        anchors.verticalCenterOffset: -6 * card.u
        width: 130 * card.u
        color: root.cAccent
    }

    Column {
        id: words
        x: icon.x + icon.width + card.pad
        anchors.verticalCenter: icon.verticalCenter
        width: side.x - x - card.pad
        spacing: 10 * card.u
        Text {
            objectName: "newPadTitle"
            width: parent.width
            text: card.info.title || ""
            color: root.cFg
            font.family: root.sans
            font.pixelSize: 44 * card.u
            font.bold: true
            elide: Text.ElideRight
        }
        Text {
            width: parent.width
            text: card.info.body || ""
            color: root.cFg
            font.family: root.sans
            font.pixelSize: 34 * card.u
            elide: Text.ElideRight
        }
    }

    Column {
        id: side
        x: parent.width - width - card.pad
        anchors.verticalCenter: icon.verticalCenter
        spacing: 12 * card.u
        Text {
            objectName: "newPadLeft"
            anchors.right: parent.right
            text: (card.info.left || 0) + " s"
            color: root.cAccent
            font.family: root.sans
            font.pixelSize: 44 * card.u
            font.bold: true
        }
        Row {
            anchors.right: parent.right
            spacing: 12 * card.u
            Glyph { anchors.verticalCenter: parent.verticalCenter; label: "B" }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: card.info.no || ""
                color: root.cDim
                font.family: root.sans
                font.pixelSize: 28 * card.u
            }
        }
    }

    Rectangle {  // the time left, inside the border
        // Full while hidden, so it doesn't sweep in from nothing when shown.
        readonly property real fraction: card.info.fraction !== undefined ? card.info.fraction : 1
        x: card.radius
        y: parent.height - card.border.width - height - 10 * card.u
        height: 8 * card.u
        radius: height / 2
        width: (parent.width - 2 * card.radius) * fraction
        color: root.cAccent
        // Only while the card is up: hidden, a change of size (the window's
        // first configure, a TV's mode) still animated it, for a second,
        // and a launch inside that second left it running on under the
        // Home menu, a frame every refresh.
        Behavior on width {
            enabled: root.live && card.visible
            NumberAnimation {
                duration: 1000
                onRunningChanged: backend.anim("newpad", running)
            }
        }
    }
}
