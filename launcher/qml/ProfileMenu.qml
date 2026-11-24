// The Profile tab shows the active player alongside the roster and profile actions.
import QtQuick

Fader {
    id: pm
    readonly property real u: root.u
    readonly property var info: backend.pmenu
    readonly property var rows: info.rows || []
    readonly property int current: info.focus || 0

    RoomGlass {
        id: panel
        objectName: "profileMenu"
        x: 120 * pm.u - padding
        y: 192 * pm.u - padding
        width: pm.width - 2 * x
        height: Math.max(456 * pm.u, actions.height) + 2 * padding

        // Fit the full player list between the avatar and the footer hints.
        readonly property real rowHeight: Math.min(84 * pm.u,
            (pm.height - y - 120 * pm.u - 2 * padding - (pm.rows.length - 1) * actions.spacing)
            / Math.max(1, pm.rows.length))

        Column {
            anchors.horizontalCenter: parent.left
            anchors.horizontalCenterOffset: panel.width * 0.27
            anchors.verticalCenter: parent.verticalCenter
            width: panel.width * 0.46
            spacing: 8 * pm.u

            Avatar {
                anchors.horizontalCenter: parent.horizontalCenter
                width: 242 * pm.u
                art: backend.header.art || ""
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                text: "Current player"
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 25 * pm.u
            }
            Text {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: backend.header.name || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 48 * pm.u
            }
        }

        Column {
            id: actions
            x: panel.width * 0.53
            anchors.verticalCenter: panel.verticalCenter
            width: panel.width - x - panel.padding
            spacing: 10 * pm.u

            Repeater {
                model: pm.rows
                delegate: Ringed {
                    id: row
                    required property int index
                    required property var modelData
                    focused: !root.modalOpen && root.tabFocus === "" && index === pm.current
                    readonly property bool person: modelData.kind === "profile"
                    objectName: "profileRow"
                    width: actions.width
                    height: panel.rowHeight

                    fill: focused ? Theme.focusTint : "transparent"
                    Avatar {
                        visible: row.person
                        x: 22 * pm.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: 48 * pm.u
                        art: row.modelData.art || ""

                    }
                    Icon {
                        visible: !row.person
                        x: 28 * pm.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: 36 * pm.u
                        height: width
                        path: row.person ? "" : row.modelData.kind === "add" ? Theme.icons.add : Theme.icons.edit
                        color: row.labelColor
                        stroke: 2
                    }
                    Text {
                        objectName: "profileLabel"
                        x: 92 * pm.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - x - 80 * pm.u
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: row.modelData.label
                        color: row.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * pm.u
                    }
                    Icon {
                        visible: row.modelData.check === true
                        anchors.right: parent.right
                        anchors.rightMargin: 28 * pm.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: 36 * pm.u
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
