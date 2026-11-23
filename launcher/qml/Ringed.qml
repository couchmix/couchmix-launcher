// Shared focus treatment for buttons and selectable rows.
import QtQuick

Item {
    id: box
    property bool focused
    property color fill: "transparent"
    property real radius: 18 * root.u
    readonly property real u: root.u

    HoloOutline {
        objectName: "ring"
        visible: box.focused
        corner: box.radius
    }

    Rectangle {
        anchors.fill: parent
        visible: box.focused || box.fill.a > 0
        radius: box.radius
        color: box.fill
    }
}
