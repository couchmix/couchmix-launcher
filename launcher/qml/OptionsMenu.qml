// A game's Options menu (Options on its tile): a raised panel beside the
// tile, 560 px wide, its rows 84 px. The focused row has a fill of its own,
// a gap of ground and the accent ring around it, as every focused row.
import QtQuick

Rectangle {
    id: menu
    property var items: []
    property int current: 0
    readonly property real u: root.u

    width: 560 * u
    height: (32 + items.length * 84 + Math.max(0, items.length - 1) * 10) * u
    radius: 30 * u
    color: Theme.raised

    Column {
        x: 16 * menu.u
        y: 16 * menu.u
        spacing: 10 * menu.u

        Repeater {
            model: menu.items
            delegate: Item {
                id: row
                required property int index
                required property string modelData
                readonly property bool focused: index === menu.current
                objectName: "optionRow"
                width: 528 * menu.u
                height: 84 * menu.u

                // The ring: 6 px of accent outside the row.
                Rectangle {
                    visible: row.focused
                    x: -6 * menu.u
                    y: x
                    width: parent.width + 12 * menu.u
                    height: parent.height + 12 * menu.u
                    radius: 24 * menu.u
                    color: "transparent"
                    border.width: 6 * menu.u
                    border.color: Theme.ring
                }
                // The row, its 5 px border the ground's colour when focused.
                Rectangle {
                    anchors.fill: parent
                    visible: row.focused
                    radius: 18 * menu.u
                    color: Theme.raised2
                    border.width: 5 * menu.u
                    border.color: Theme.ground
                }
                Text {
                    objectName: "optionLabel"
                    x: 31 * menu.u
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width - 62 * menu.u
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: row.modelData
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 30 * menu.u
                }
            }
        }
    }
}
