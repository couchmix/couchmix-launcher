// A vertical list of choices with a highlight that moves to the focused
// one: the Home menu and the Controllers screen. Taller than maxHeight, it
// scrolls a row at a time to keep the focused one in view (Controllers can
// list any number of paired pads). details are short texts at the right end
// of each row, e.g. a battery level; the label is cut short before them.
import QtQuick

Item {
    id: menu
    property var labels: []
    property var details: []
    property int current: 0
    property bool animate: true
    property real rowH: 84 * root.u
    property real step: 100 * root.u
    property color idle: root.cPanel
    property real fontSize: 34 * root.u
    property real maxHeight: 100000
    readonly property real fullHeight: Math.max(0, labels.length * step - (step - rowH))
    readonly property int shown: Math.max(1, Math.floor((maxHeight + step - rowH) / step))
    property int first: 0

    height: Math.min(fullHeight, shown * step - (step - rowH))
    clip: fullHeight > height

    function keepInView() {
        var last = Math.max(0, labels.length - shown)
        if (current < first)
            first = current
        else if (current >= first + shown)
            first = current - shown + 1
        first = Math.max(0, Math.min(first, last))
    }
    onCurrentChanged: keepInView()
    onLabelsChanged: keepInView()
    onShownChanged: keepInView()

    Item {
        id: rows
        width: menu.width
        height: menu.fullHeight
        y: -menu.first * menu.step
        Behavior on y {
            enabled: menu.animate
            NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("scroll", running) }
        }

        Rectangle {
            objectName: "menuHighlight"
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
                id: row
                required property int index
                required property string modelData
                readonly property bool focused: index === menu.current
                readonly property string detail: menu.details[index] || ""
                y: index * menu.step
                width: menu.width
                height: menu.rowH
                Rectangle {
                    anchors.fill: parent
                    radius: 16 * root.u
                    color: menu.idle
                    visible: !row.focused
                }
                Text {
                    objectName: "menuLabel"
                    x: 36 * root.u
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width - 72 * root.u - (row.detail ? side.implicitWidth + 24 * root.u : 0)
                    elide: Text.ElideRight
                    text: row.modelData
                    color: row.focused ? root.cBg : root.cFg
                    font.family: root.sans
                    font.pixelSize: menu.fontSize
                    font.bold: true
                }
                Text {
                    id: side
                    objectName: "menuDetail"
                    visible: row.detail !== ""
                    anchors.right: parent.right
                    anchors.rightMargin: 36 * root.u
                    anchors.verticalCenter: parent.verticalCenter
                    text: row.detail
                    color: row.focused ? root.cBg : root.cDim
                    font.family: root.sans
                    font.pixelSize: menu.fontSize * 0.82
                }
            }
        }
    }
}
