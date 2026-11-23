import QtQuick

Item {
    id: badge
    property string art
    property bool highlighted: false
    height: width

    Image {
        readonly property real unitScale: artwork.paintedWidth / Math.max(1, artwork.sourceSize.width)
        readonly property real stroke: Math.max(2.5 * root.u, badge.width * 0.025)
        readonly property int radius: Math.min(16, Math.max(1, Math.round(stroke / (unitScale || 1))))
        anchors.centerIn: artwork
        width: artwork.paintedWidth + 2 * radius * unitScale
        height: artwork.paintedHeight + 2 * radius * unitScale
        source: badge.highlighted && badge.visible && artwork.status === Image.Ready
                ? "image://avataroutline/" + badge.art + "/" + radius + "/" + Theme.ring.toString().slice(1)
                : ""
        mipmap: true
    }

    Image {
        id: artwork
        objectName: "avatarArt"
        anchors.fill: parent
        source: badge.art ? "../assets/avatars/" + badge.art.toLowerCase() + ".png" : ""
        fillMode: Image.PreserveAspectFit
        mipmap: true
    }
}
