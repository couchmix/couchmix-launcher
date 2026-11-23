import QtQuick

// Soften the inactive screen with the same room or cover sampled by the glass.
Item {
    anchors.fill: parent

    Image {
        readonly property real zoom: root.gameArt ? 1 : root.roomZoom
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        width: parent.width * zoom
        height: parent.height * zoom
        source: visible ? root.glassTexture : ""
        fillMode: Image.PreserveAspectCrop
        opacity: 0.68
    }

    Rectangle {
        anchors.fill: parent
        color: Theme.scrim
    }
}
