// A vertical list of choices with a highlight that moves to the focused
// one: the Home menu and the Controllers screen.
import QtQuick

Item {
    id: menu
    property var labels: []
    property int current: 0
    property bool animate: true
    property real rowH: 84 * root.u
    property real step: 100 * root.u
    property color idle: root.cPanel
    property real fontSize: 34 * root.u

    height: labels.length * step

    Rectangle {
        visible: menu.labels.length > 0
        width: menu.width
        height: menu.rowH
        radius: 16 * root.u
        color: root.cAccent
        y: menu.current * menu.step
        Behavior on y {
            enabled: menu.animate
            NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
        }
    }

    Repeater {
        model: menu.labels
        delegate: Item {
            required property int index
            required property string modelData
            readonly property bool focused: index === menu.current
            y: index * menu.step
            width: menu.width
            height: menu.rowH
            Rectangle {
                anchors.fill: parent
                radius: 16 * root.u
                color: menu.idle
                visible: !parent.focused
            }
            Text {
                x: 36 * root.u
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - 72 * root.u
                elide: Text.ElideRight
                text: parent.modelData
                color: parent.focused ? root.cBg : root.cFg
                font.family: root.sans
                font.pixelSize: menu.fontSize
                font.bold: true
            }
        }
    }
}
