// The TV's modes, picked from a list over Settings: A on
// Display's TV mode opens it. Drawn as the power menu is (Power.qml): the
// screen under the ground's scrim, a raised panel in the middle under its
// title, 84 px rows, the focused one enlarged. Automatic first, saying what
// it would pick; the mode in use ticked. A TV can offer 44, so seven show
// at a time, the list scrolling to the focus, and the title row says
// which ("1–7 of 44"). A chooses (the Keep dialog follows), B goes back.
import QtQuick

Item {
    id: pick
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.picker
    readonly property var rows: info.rows || []
    readonly property bool open: rows.length > 0
    readonly property bool stacked: info.stacked === true

    visible: shown && open

    ModalBackdrop {}

    RoomGlass {
        id: panel
        objectName: "picker"
        anchors.centerIn: parent
        width: 760 * pick.u
        height: list.y + list.height + padding

        Text {
            objectName: "pickerTitle"
            x: panel.padding + 31 * pick.u
            y: panel.padding + 42 * pick.u - height / 2
            // A network's name can be 32 characters: cut short inside the
            // panel, clear of "1–7 of 44".
            width: Math.min(implicitWidth, parent.width - 2 * x
                            - (pickerMore.text !== "" ? pickerMore.implicitWidth + 24 * pick.u : 0))
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: pick.info.title || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 36 * pick.u
        }
        Text {
            id: pickerMore
            objectName: "pickerMore"
            anchors.right: parent.right
            anchors.rightMargin: panel.padding + 31 * pick.u
            y: panel.padding + 42 * pick.u - height / 2
            textFormat: Text.PlainText
            text: pick.info.more || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * pick.u
        }

        Column {
            id: list
            x: panel.padding
            y: panel.padding + 84 * pick.u
            width: panel.width - 2 * panel.padding
            spacing: 10 * pick.u
            Repeater {
                model: pick.rows
                delegate: Ringed {
                    id: row
                    required property var modelData
                    objectName: "pickerRow"
                    width: list.width
                    height: 84 * pick.u
                    focused: modelData.focused === true
                    fill: focused ? Theme.focusTint : "transparent"

                    Text {
                        id: label
                        x: 31 * pick.u
                        y: (row.height - height - (pick.stacked ? detail.height : 0)) / 2
                        width: pick.stacked ? row.width - 2 * x
                                            : Math.min(implicitWidth, row.width - 62 * pick.u - 56 * pick.u
                                                       - (detail.visible ? detail.implicitWidth + 20 * pick.u : 0))
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: row.modelData.label
                        color: row.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * pick.u
                    }
                    // Automatic's: the mode it would pick.
                    Text {
                        id: detail
                        visible: text !== ""
                        x: pick.stacked ? label.x : label.x + label.width + 20 * pick.u
                        y: pick.stacked ? label.y + label.height : (row.height - height) / 2
                        width: pick.stacked ? label.width : implicitWidth
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: row.modelData.detail || ""
                        // Muted as fitted against the panel and its focused row.
                        color: row.focused ? Theme.focusDetail : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: (pick.stacked ? 24 : 28) * pick.u
                    }
                    Icon {
                        objectName: "pickerTick"
                        visible: row.modelData.check === true
                        anchors.right: parent.right
                        anchors.rightMargin: 31 * pick.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: 36 * pick.u
                        height: width
                        path: Theme.icons.check
                        color: row.labelColor
                        stroke: 2
                    }
                }
            }
        }
    }

}
