// Player artwork stays transparent. Outside the picker a small pip
// identifies the profile colour.
import QtQuick

Item {
    id: badge
    property string art
    property color fill: "transparent"
    height: width

    Image {
        objectName: "avatarArt"
        anchors.fill: parent
        source: badge.art ? "../assets/avatars/" + badge.art.toLowerCase() + ".png" : ""
        fillMode: Image.PreserveAspectFit
        mipmap: true
    }

    Rectangle {
        visible: badge.art !== "" && badge.fill.a > 0
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        width: Math.max(6 * root.u, badge.width * 0.12)
        height: width
        radius: width / 2
        color: badge.fill
    }
}
