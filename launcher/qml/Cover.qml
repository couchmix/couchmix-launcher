// A game's generated cover, without its name: its family's colour, one big
// shape and a scatter of small ones, the same every time for the same id
// (couchmix_launcher/covers.py, the mockups' cover()). The shapes come in
// the mockups' 400 by 400 units, each a disc or a turned square seen
// through an upright clip, and are scaled to the item. Drawn once into a
// texture (layer): a tile that grows or moves scales one image, and an
// idle screen costs nothing.
import QtQuick

Item {
    id: c
    property var spec: ({})
    readonly property real k: width / 400

    layer.enabled: true
    layer.smooth: true

    Rectangle {
        anchors.fill: parent
        color: c.spec.bg || Theme.raised
    }

    Repeater {
        model: c.spec.shapes || []
        delegate: Item {
            required property var modelData
            x: modelData.x * c.k
            y: modelData.y * c.k
            width: modelData.w * c.k
            height: modelData.h * c.k
            clip: modelData.clip

            Rectangle {
                x: parent.modelData.rx * c.k
                y: parent.modelData.ry * c.k
                width: parent.modelData.rw * c.k
                height: parent.modelData.rh * c.k
                radius: parent.modelData.radius * c.k
                rotation: parent.modelData.rot
                antialiasing: true
                color: parent.modelData.fill ? parent.modelData.color : "transparent"
                border.width: parent.modelData.border * c.k
                border.color: parent.modelData.color
            }
        }
    }

    Image {
        anchors.fill: parent
        source: c.spec.image || ""
        fillMode: Image.PreserveAspectCrop
        smooth: true
    }
}
