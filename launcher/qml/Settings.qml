// Settings. Left: Display, Sound, Storage, About, Restart, Shut down and
// Back (from Display, the TV's modes take their place). Right: what the
// focused row is now, as lines of facts, a bar (the volume, or the storage
// used) and a note. All of it is the backend's (console.settings_view),
// fed by couchmix-system and the supervisor.
import QtQuick

Fader {
    id: set

    readonly property real u: root.u
    readonly property real margin: 120 * u
    readonly property var info: backend.settings
    readonly property var items: info.items || []
    readonly property var panel: info.panel || ({})
    readonly property bool hasBar: panel.bar !== undefined && panel.bar > -2

    Text {
        x: set.margin
        y: 48 * set.u
        text: set.info.title || ""
        color: root.cFg
        font.family: root.sans
        font.pixelSize: 56 * set.u
        font.bold: true
    }

    Menu {
        id: list
        objectName: "setList"
        x: set.margin
        y: 200 * set.u
        width: 760 * set.u
        labels: set.items.map(function (i) { return i.label })
        details: set.items.map(function (i) { return i.detail })
        current: set.info.focus || 0
        animate: set.active && root.live
        maxHeight: set.height - 100 * set.u - y  // down to the hints
    }

    Column {
        id: side
        objectName: "setPanel"
        x: list.x + list.width + 100 * set.u
        y: list.y
        width: set.width - x - set.margin
        spacing: 22 * set.u
        visible: set.panel.title !== undefined

        Text {
            width: parent.width
            text: set.panel.title || ""
            color: root.cFg
            font.family: root.sans
            font.pixelSize: 42 * set.u
            font.bold: true
            elide: Text.ElideRight
        }

        Rectangle {
            objectName: "setBar"
            visible: set.hasBar
            width: parent.width
            height: 24 * set.u
            radius: height / 2
            color: root.cPanel
            Rectangle {
                visible: set.hasBar && set.panel.bar > 0
                height: parent.height
                width: Math.max(parent.height, parent.width * Math.min(1, set.hasBar ? set.panel.bar : 0))
                radius: parent.radius
                color: root.tone(set.panel.barTone)
                Behavior on width {
                    enabled: set.active && root.live
                    NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("bar", running) }
                }
            }
        }

        Column {
            width: parent.width
            spacing: 10 * set.u
            Repeater {
                model: set.panel.lines || []
                delegate: Item {
                    required property var modelData
                    width: side.width
                    height: Math.max(label.height, value.height)
                    Text {
                        id: label
                        width: 250 * set.u
                        text: parent.modelData.label
                        color: root.cDim
                        font.family: root.sans
                        font.pixelSize: 30 * set.u
                    }
                    Text {
                        id: value
                        x: label.width
                        width: parent.width - x
                        text: parent.modelData.value
                        color: parent.modelData.dim ? root.cDim : root.cFg
                        font.family: root.sans
                        font.pixelSize: 30 * set.u
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                    }
                }
            }
        }

        Text {
            width: parent.width
            visible: text !== ""
            text: set.panel.note || ""
            color: set.panel.tone === "bad" ? root.cBad : root.cDim
            font.family: root.sans
            font.pixelSize: 30 * set.u
            wrapMode: Text.Wrap
        }
    }
}
