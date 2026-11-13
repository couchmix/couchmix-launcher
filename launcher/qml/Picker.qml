// The TV's modes, picked from a list over Settings (milestone 015): A on
// Display's TV mode opens it. Drawn as the power menu is (Power.qml): the
// screen under the ground's scrim, a raised panel in the middle under its
// title, 84 px rows, the focused one ringed. Automatic first, saying what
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

    visible: shown && open

    Rectangle {
        anchors.fill: parent
        color: Theme.scrim
    }

    Rectangle {
        objectName: "picker"
        anchors.centerIn: parent
        width: 760 * pick.u
        height: list.y + list.height + 16 * pick.u
        radius: 30 * pick.u
        color: Theme.raised

        Text {
            objectName: "pickerTitle"
            x: 47 * pick.u  // the rows' words: 16 px of panel, then 31 into the row
            y: (16 + 42) * pick.u - height / 2
            // A network's name can be 32 characters: cut short inside the
            // panel, clear of "1–7 of 44" (milestone 018's review).
            width: Math.min(implicitWidth, parent.width - 2 * 47 * pick.u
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
            anchors.rightMargin: 47 * pick.u
            y: (16 + 42) * pick.u - height / 2
            textFormat: Text.PlainText
            text: pick.info.more || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * pick.u
        }

        Column {
            id: list
            x: 16 * pick.u
            y: 100 * pick.u
            spacing: 10 * pick.u
            Repeater {
                model: pick.rows
                delegate: Ringed {
                    id: row
                    required property var modelData
                    objectName: "pickerRow"
                    width: 728 * pick.u
                    height: 84 * pick.u
                    focused: modelData.focused === true
                    fill: focused ? Theme.raised2 : "transparent"

                    Text {
                        id: label
                        x: 31 * pick.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: Math.min(implicitWidth, row.width - 62 * pick.u - 56 * pick.u
                                        - (detail.visible ? detail.implicitWidth + 20 * pick.u : 0))
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: row.modelData.label
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * pick.u
                    }
                    // Automatic's: the mode it would pick.
                    Text {
                        id: detail
                        visible: text !== ""
                        x: label.x + label.width + 20 * pick.u
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: row.modelData.detail || ""
                        // Muted as fitted against the panel and its focused row.
                        color: row.focused ? Theme.mutedOnFocus : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 28 * pick.u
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
                        color: Theme.text
                        stroke: 2
                    }
                }
            }
        }
    }

    // Its hints, where every screen has them (Main.qml's are under the
    // scrim).
    Hints {
        objectName: "pickerHints"
        anchors.right: parent.right
        anchors.rightMargin: 120 * pick.u
        y: parent.height - (48 + 56) * pick.u
        hints: backend.hints
    }
}
