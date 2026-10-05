// Game info (milestone 014: the old game page, its layout not yet
// restyled). Left: the cover and the buttons (Play anyway, Allow or Deny
// network, Clear save data: whichever apply, from console.page_actions).
// Right: the name, what state it's in (the most important line), the
// manifest's facts with "Not provided" where it says nothing, the save
// data, and notes.
import QtQuick

Fader {
    id: page

    readonly property real u: root.u
    readonly property var info: backend.page
    readonly property var status: backend.pageStatus
    readonly property var actions: info.actions || []
    readonly property real margin: 120 * u
    readonly property real side: 380 * u
    // Up to seven buttons (a game that asks for the network, before it's
    // been allowed or denied, with save data): past five they close up to
    // stay on the screen.
    readonly property real buttonRoom: height - 40 * u - buttons.y
    readonly property real buttonStep: Math.min(90 * u, buttonRoom / Math.max(1, actions.length))
    readonly property real buttonH: Math.min(76 * u, buttonStep - 10 * u)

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
        objectName: "buttons"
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
                objectName: "pageButton"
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
        objectName: "about"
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
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
        }
        Text {
            width: parent.width
            text: page.status.status || ""
            color: root.tone(page.status.tone)
            font.family: root.sans
            font.pixelSize: 36 * page.u
            wrapMode: Text.Wrap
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
    }

    // The facts, then the notes, down to the hints and no further: a long
    // address, many network domains and several notes can't all fit. A line
    // that would cross the bottom isn't drawn, nor anything after it, as in
    // the stand-in.
    Column {
        id: details
        objectName: "details"
        x: about.x
        y: about.y + about.height + 26 * page.u
        width: about.width
        spacing: 6 * page.u
        readonly property real room: page.height - 100 * page.u - y

        Repeater {
            model: page.info.facts || []
            delegate: Item {
                required property var modelData
                width: details.width
                height: Math.max(label.height, value.height) + 6 * page.u
                opacity: y + height <= details.room ? 1 : 0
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
                width: details.width
                opacity: y + height <= details.room ? 1 : 0
                text: modelData
                color: root.cAccent
                font.family: root.sans
                font.pixelSize: 28 * page.u
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
            }
        }
    }
}
