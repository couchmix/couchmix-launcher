import QtQuick

Item {
    id: badge
    property string art
    height: width

    Image {
        id: artwork
        objectName: "avatarArt"
        anchors.fill: parent
        source: badge.art ? "../assets/avatars/" + badge.art.toLowerCase() + ".png" : ""
        fillMode: Image.PreserveAspectFit
        mipmap: true
    }
}
