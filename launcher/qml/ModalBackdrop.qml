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
        // The veil sits over the whole screen. Keep the cover's scene exposure
        // here; its ungraded glass sample belongs inside a tinted panel.
        source: visible ? (root.gameArt ? root.coverTexture(root.gameArt) : root.glassTexture) : ""
        fillMode: Image.PreserveAspectCrop
        opacity: 0.68
    }

    Rectangle {
        anchors.fill: parent
        color: Theme.scrim
    }
}
