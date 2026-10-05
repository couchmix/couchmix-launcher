// A row or button that can take the focus, as the mockups draw one: its
// fill (none at rest on the ground), and while it has the focus a 5 px
// border of ground inside it and the 6 px accent ring outside (their
// border and outline). What it says goes inside, as its children.
import QtQuick

Item {
    id: box
    property bool focused
    property color fill: "transparent"
    property real radius: 18 * root.u
    readonly property real u: root.u

    Rectangle {
        objectName: "ring"
        visible: box.focused
        x: -6 * box.u
        y: x
        width: box.width + 12 * box.u
        height: box.height + 12 * box.u
        radius: box.radius + 6 * box.u
        color: "transparent"
        border.width: 6 * box.u
        border.color: Theme.ring
    }

    Rectangle {
        anchors.fill: parent
        visible: box.focused || box.fill.a > 0
        radius: box.radius
        color: box.fill
        border.width: box.focused ? 5 * box.u : 0
        border.color: Theme.ground
    }
}
