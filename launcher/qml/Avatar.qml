import QtQuick

Item {
    id: badge
    property string art
    property bool highlighted: false
    height: width

    HoloOutline {
        visible: badge.highlighted && artwork.status === Image.Ready
        readonly property real unitScale: artwork.paintedWidth / Math.max(1, artwork.sourceSize.width)
        readonly property int nativeRadius: Math.min(16, Math.max(1, Math.round(
            Math.max(2.5 * root.u, badge.width * 0.025) / (unitScale || 1))))
        stroke: nativeRadius * unitScale
        silhouette: visible ? "image://avataroutline/" + badge.art + "/" + nativeRadius + "/ffffff" : ""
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
