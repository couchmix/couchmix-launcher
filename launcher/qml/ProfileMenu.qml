// The profile menu (milestone 017), A on the top bar's avatar: everything
// under the ground's scrim, as behind a game's Options menu, the avatar
// kept clear with its ring, and a raised panel under it, at the right as
// the bar's buttons are. Its rows are the Options menu's (84 px, the
// focused one filled and ringed): every profile with its avatar, the one
// playing ticked, then Add profile and Edit profile.
import QtQuick

Item {
    id: pm
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.pmenu
    readonly property var rows: info.rows || []
    readonly property int current: info.focus || 0

    visible: shown && rows.length > 0

    Rectangle {
        anchors.fill: parent
        color: Theme.scrim
    }

    // The avatar, where the top bar has it (TopBar.qml: 120 px in, the
    // gear 56 px, 28 px between), over the scrim and ringed.
    Item {
        x: pm.width - (120 + 56 + 28 + 56) * pm.u
        y: 60 * pm.u
        width: 56 * pm.u
        height: width
        Rectangle {
            anchors.centerIn: parent
            width: parent.width + 22 * pm.u
            height: width
            radius: width / 2
            color: "transparent"
            border.width: 6 * pm.u
            border.color: Theme.ring
        }
        Avatar {
            anchors.fill: parent
            initial: backend.header.initial || ""
            fill: backend.header.fill || Theme.raised2
            ink: backend.header.ink || Theme.text
        }
    }

    Rectangle {
        id: panel
        objectName: "profileMenu"
        x: pm.width - 120 * pm.u - width
        y: 136 * pm.u
        width: 560 * pm.u
        height: (32 + pm.rows.length * 84 + Math.max(0, pm.rows.length - 1) * 10) * pm.u
        radius: 30 * pm.u
        color: Theme.raised

        Column {
            x: 16 * pm.u
            y: 16 * pm.u
            spacing: 10 * pm.u

            Repeater {
                model: pm.rows
                delegate: Item {
                    id: row
                    required property int index
                    required property var modelData
                    readonly property bool focused: index === pm.current
                    readonly property bool person: modelData.kind === "profile"
                    objectName: "profileRow"
                    width: 528 * pm.u
                    height: 84 * pm.u

                    Rectangle {
                        visible: row.focused
                        x: -6 * pm.u
                        y: x
                        width: parent.width + 12 * pm.u
                        height: parent.height + 12 * pm.u
                        radius: 24 * pm.u
                        color: "transparent"
                        border.width: 6 * pm.u
                        border.color: Theme.ring
                    }
                    Rectangle {
                        anchors.fill: parent
                        visible: row.focused
                        radius: 18 * pm.u
                        color: Theme.raised2
                        border.width: 5 * pm.u
                        border.color: Theme.ground
                    }
                    Avatar {
                        visible: row.person
                        x: 22 * pm.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: 48 * pm.u
                        initial: row.modelData.initial || ""
                        fill: row.modelData.fill || Theme.raised2
                        ink: row.modelData.ink || Theme.text
                    }
                    Icon {
                        visible: !row.person
                        x: 28 * pm.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: 36 * pm.u
                        height: width
                        path: row.person ? "" : row.modelData.kind === "add" ? Theme.icons.add : Theme.icons.edit
                        color: Theme.text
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
                        color: Theme.text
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
                        color: Theme.text
                        stroke: 2
                    }
                }
            }
        }
    }
}
