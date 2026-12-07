// The right edge stays readable over either a frozen game or a live Steam session.
import QtQuick

Item {
    id: drawer
    readonly property real u: root.u
    readonly property var info: backend.quickMenu
    readonly property var rows: info.rows || []

    Rectangle {
        anchors.fill: parent
        color: "#36000000"
    }

    RoomGlass {
        id: panel
        objectName: "quickMenuPanel"
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        width: 620 * drawer.u

        Column {
            id: header
            x: panel.padding
            y: panel.padding
            width: panel.width - 2 * x
            spacing: 6 * drawer.u
            Text {
                width: parent.width
                textFormat: Text.PlainText
                text: drawer.info.game || ""
                elide: Text.ElideRight
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 25 * drawer.u
            }
            Text {
                width: parent.width
                textFormat: Text.PlainText
                text: drawer.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 42 * drawer.u
            }
            Text {
                width: parent.width
                visible: text !== ""
                wrapMode: Text.WordWrap
                textFormat: Text.PlainText
                text: drawer.info.note || ""
                color: Theme.muted
                font.family: Theme.sans
                font.pixelSize: 24 * drawer.u
            }
        }

        Column {
            id: list
            x: panel.padding
            y: header.y + header.height + 24 * drawer.u
            width: panel.width - 2 * x
            spacing: 6 * drawer.u
            Repeater {
                model: drawer.rows
                delegate: Ringed {
                    id: entry
                    required property int index
                    required property var modelData
                    width: list.width
                    height: 65 * drawer.u
                    focused: !root.modalOpen && index === drawer.info.index
                    fill: focused ? Theme.focusTint : "transparent"

                    Row {
                        id: texts
                        x: 18 * drawer.u
                        width: parent.width - 2 * x
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.verticalCenterOffset: entry.modelData.level >= 0 ? -7 * drawer.u : 0
                        spacing: 12 * drawer.u
                        Text {
                            id: label
                            width: entry.modelData.detail ? texts.width / 2 : texts.width
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: entry.modelData.label
                            color: entry.focused ? Theme.focusText : entry.modelData.enabled ? Theme.text : Theme.muted
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 26 * drawer.u
                        }
                        Text {
                            id: detail
                            visible: text !== ""
                            width: Math.max(0, texts.width - label.width - texts.spacing)
                            horizontalAlignment: Text.AlignRight
                            anchors.verticalCenter: parent.verticalCenter
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: entry.modelData.detail
                            color: entry.focused ? Theme.focusDetail : Theme.muted
                            font.family: Theme.sans
                            font.pixelSize: 22 * drawer.u
                        }
                    }
                    Rectangle {
                        visible: entry.modelData.level >= 0
                        x: texts.x
                        y: parent.height - 13 * drawer.u
                        width: texts.width
                        height: 5 * drawer.u
                        radius: height / 2
                        color: Theme.raised2
                        Rectangle {
                            height: parent.height
                            width: parent.width * Math.max(0, entry.modelData.level)
                            radius: parent.radius
                            color: entry.focused ? Theme.focusText : Theme.accent
                        }
                    }
                }
            }
        }

        Column {
            anchors.left: list.left
            anchors.right: list.right
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 30 * drawer.u
            spacing: 6 * drawer.u
            Text {
                width: parent.width
                visible: text !== ""
                textFormat: Text.PlainText
                text: drawer.info.hint || drawer.info.more || ""
                wrapMode: Text.WordWrap
                color: Theme.muted
                font.family: Theme.sans
                font.pixelSize: 23 * drawer.u
            }
            Text {
                textFormat: Text.PlainText
                text: drawer.info.back || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 24 * drawer.u
            }
        }
    }
}
