// A game's page. Left: the cover and the buttons (Play, Download, Retry,
// Cancel, Uninstall, Remove, Clear save data, Back: whichever apply, from
// library_ui.actions). Right: the name, what state it's in (the most
// important line), the manifest's facts with "Not provided" where it says
// nothing, the save data, and notes.
import QtQuick

Fader {
    id: page

    readonly property real u: root.u
    readonly property var info: backend.page
    readonly property var status: backend.pageStatus
    readonly property var actions: info.actions || []
    readonly property real margin: 120 * u
    readonly property real side: 380 * u
    readonly property real buttonH: 76 * u
    readonly property real buttonStep: 90 * u

    Cover {
        id: cover
        x: page.margin
        y: 128 * page.u
        width: page.side
        height: page.side
        spec: page.info.cover || ({})
    }

    Item {
        id: buttons
        x: page.margin
        y: cover.y + cover.height + 36 * page.u
        width: page.side

        Rectangle {
            id: highlight
            visible: page.actions.length > 0
            width: buttons.width
            height: page.buttonH
            radius: 14 * page.u
            color: root.cAccent
            y: (page.info.focus || 0) * page.buttonStep
            Behavior on y {
                enabled: page.active && root.live
                NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
            }
        }

        Repeater {
            model: page.actions
            delegate: Rectangle {
                required property int index
                required property string modelData
                readonly property bool focused: index === page.info.focus
                y: index * page.buttonStep
                width: buttons.width
                height: page.buttonH
                radius: 14 * page.u
                color: focused ? "transparent" : root.cPanel
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 24 * page.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    text: parent.modelData
                    color: parent.focused ? root.cBg : root.cFg
                    font.family: root.sans
                    font.pixelSize: 30 * page.u
                    font.bold: true
                }
            }
        }
    }

    Column {
        id: about
        x: cover.x + cover.width + 80 * page.u
        y: 118 * page.u
        width: parent.width - x - page.margin
        spacing: 10 * page.u

        Text {
            width: parent.width
            text: page.info.name || ""
            color: root.cFg
            font.family: root.sans
            font.pixelSize: 56 * page.u
            font.bold: true
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
        }
        Text {
            width: parent.width
            text: page.status.status || ""
            color: root.tone(page.status.tone)
            font.family: root.sans
            font.pixelSize: 36 * page.u
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
        }
        Text {
            width: parent.width
            visible: text !== ""
            text: page.status.detail || ""
            color: root.cDim
            font.family: root.sans
            font.pixelSize: 28 * page.u
            elide: Text.ElideRight
        }
        Item {
            width: parent.width
            height: 40 * page.u
            visible: page.status.progress !== undefined && page.status.progress > -2
            ProgressBar {
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width
                height: 18 * page.u
                value: page.status.progress === undefined ? 0 : page.status.progress
                live: page.active && root.live
            }
        }
        Item { width: 1; height: 16 * page.u }

        Repeater {
            model: page.info.facts || []
            delegate: Item {
                required property var modelData
                width: about.width
                height: Math.max(label.height, value.height) + 8 * page.u
                Text {
                    id: label
                    width: 230 * page.u
                    text: parent.modelData.label
                    color: root.cDim
                    font.family: root.sans
                    font.pixelSize: 30 * page.u
                }
                Text {
                    id: value
                    x: label.width
                    width: parent.width - x
                    text: parent.modelData.value
                    color: parent.modelData.dim ? root.cDim : root.cFg
                    font.family: root.sans
                    font.pixelSize: 30 * page.u
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                }
            }
        }

        Item { width: 1; height: 8 * page.u }

        Repeater {
            model: page.info.notes || []
            delegate: Text {
                required property string modelData
                width: about.width
                text: modelData
                color: root.cAccent
                font.family: root.sans
                font.pixelSize: 28 * page.u
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                elide: Text.ElideRight
            }
        }
    }
}
