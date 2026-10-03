// Controllers. Left: pair a new one, forget a paired one (couchmix-bt's
// list). Right: who's playing, by player number, with battery (from
// couchmix-input), which is what the slots mean in a game.
import QtQuick

Fader {
    id: ctl

    readonly property real u: root.u
    readonly property real margin: 120 * u
    readonly property var info: backend.controllers
    readonly property var items: info.items || []

    Text {
        x: ctl.margin
        y: 48 * ctl.u
        text: "Controllers"
        color: root.cFg
        font.family: root.sans
        font.pixelSize: 56 * ctl.u
        font.bold: true
    }
    Text {
        x: ctl.margin
        y: 128 * ctl.u
        visible: ctl.info.bt === false
        text: "Bluetooth isn't running, so pairing and forgetting don't work right now."
        color: root.cBad
        font.family: root.sans
        font.pixelSize: 30 * ctl.u
    }

    Menu {
        id: list
        x: ctl.margin
        y: 200 * ctl.u
        width: 900 * ctl.u
        labels: ctl.items.map(function (i) { return i.label })
        current: ctl.info.focus || 0
        animate: ctl.active && root.live
    }
    Repeater {  // battery levels, at the right end of each paired pad's row
        model: ctl.items
        delegate: Text {
            required property int index
            required property var modelData
            visible: modelData.battery !== ""
            anchors.right: list.right
            anchors.rightMargin: 36 * ctl.u
            y: list.y + index * list.step + (list.rowH - height) / 2
            text: modelData.battery
            color: index === list.current ? root.cBg : root.cDim
            font.family: root.sans
            font.pixelSize: 28 * ctl.u
        }
    }

    Column {
        x: list.x + list.width + 100 * ctl.u
        y: list.y
        width: parent.width - x - ctl.margin
        spacing: 22 * ctl.u

        Text {
            text: "Players"
            color: root.cDim
            font.family: root.sans
            font.pixelSize: 34 * ctl.u
            font.bold: true
        }
        Text {
            visible: backend.players.length === 0
            width: parent.width
            text: "No controllers connected. Plug one in, or pair one."
            color: root.cDim
            font.family: root.sans
            font.pixelSize: 30 * ctl.u
            wrapMode: Text.WordWrap
        }
        Repeater {
            model: backend.players
            delegate: Row {
                required property var modelData
                spacing: 18 * ctl.u
                Glyph {
                    anchors.verticalCenter: parent.verticalCenter
                    label: "P" + parent.modelData.slot
                    fill: parent.modelData.silent ? root.cBad : root.cAccent
                }
                Column {
                    Text {
                        text: parent.parent.modelData.name
                        color: root.cFg
                        font.family: root.sans
                        font.pixelSize: 32 * ctl.u
                    }
                    Text {
                        readonly property var p: parent.parent.modelData
                        visible: text !== ""
                        text: p.silent ? "Not responding" : p.battery ? "Battery " + p.battery : ""
                        color: p.silent ? root.cBad : root.cDim
                        font.family: root.sans
                        font.pixelSize: 26 * ctl.u
                    }
                }
            }
        }
    }
}
