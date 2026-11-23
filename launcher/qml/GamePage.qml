// Game info: the old game page in milestone 014's design, laid out as
// Settings is. At the top, the game's cover (its tile, without the name),
// its name, and the state it's in with the icon its tile's badge has.
// Under that, at left, its buttons as Settings' rows, 480 px wide: what A
// on its tile does first (Resume, Play, Play anyway, Download, Cancel
// download), then the network permission, Delete and Clear save data
// (console.page_actions). At right, from 720 px, the
// facts the record has (none it doesn't), then any notes.
import QtQuick

Fader {
    id: page

    readonly property real u: root.u
    readonly property var info: backend.page
    readonly property var status: backend.pageStatus
    readonly property var actions: info.actions || []
    readonly property int sel: info.focus || 0
    readonly property real edge: 120 * u
    readonly property real headY: 160 * u
    readonly property real side: 200 * u  // the cover
    readonly property real below: 400 * u  // the buttons and the facts start here
    readonly property real rowH: 84 * u
    readonly property real step: 92 * u  // a row and the 8 px between rows
    // Nothing goes lower: the hints are under it.
    readonly property real floor: 940 * u

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    RoomGlass {
        x: page.edge - 28 * page.u
        y: page.headY - 24 * page.u
        width: page.width - 2 * x
        height: Math.min(page.floor, Math.max(buttons.y + buttons.height,
                                              details.y + details.height)) + 24 * page.u - y
    }

    Tile {
        objectName: "pageCover"
        x: page.edge
        y: page.headY
        kind: "game"
        target: page.side
        cover: page.info.cover || ({})
    }

    // The name, as the other screens' headings; the state under it.
    Column {
        id: about
        objectName: "about"
        x: page.edge + page.side + 40 * page.u
        y: page.headY
        width: page.width - x - page.edge
        spacing: 10 * page.u

        Text {
            objectName: "pageName"
            width: parent.width
            textFormat: Text.PlainText
            text: page.info.name || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 48 * page.u
            font.letterSpacing: -0.48 * page.u
            elide: Text.ElideRight
            maximumLineCount: 1
        }

        Item {
            id: stateLine
            readonly property bool marked: (page.status.icon || "") !== ""
            width: parent.width
            height: line.height

            FontMetrics {
                id: lineMetrics
                font: line.font
            }
            Icon {
                visible: stateLine.marked
                // Centred on the first line.
                y: (lineMetrics.height - height) / 2
                width: 30 * page.u
                height: width
                path: stateLine.marked ? Theme.icons[page.status.icon] : ""
                color: page.toneColor(page.status.tone)
                stroke: 2.4
            }
            Text {
                id: line
                objectName: "pageState"
                x: stateLine.marked ? 44 * page.u : 0
                width: parent.width - x
                textFormat: Text.PlainText
                text: page.status.status || ""
                color: page.toneColor(page.status.tone)
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 30 * page.u
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
            }
        }

        Text {
            width: parent.width
            visible: text !== ""
            textFormat: Text.PlainText
            text: page.status.detail || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * page.u
            elide: Text.ElideRight
            maximumLineCount: 1
        }

        Item {
            width: parent.width
            height: 28 * page.u
            visible: page.status.progress !== undefined && page.status.progress > -2
            ProgressBar {
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(parent.width, 640 * page.u)
                height: 12 * page.u
                value: page.status.progress === undefined ? 0 : page.status.progress
                live: page.active && root.live
            }
        }
    }

    Item {
        id: buttons
        objectName: "buttons"
        x: page.edge
        y: page.below
        width: 480 * page.u
        height: page.actions.length * page.step

        // The focus, as Settings' rows have it: the row's fill inside a
        // 5 px border of ground, and the accent ring around that. It
        // slides to the focused row.
        Item {
            id: focusBox
            objectName: "pageFocus"
            visible: page.actions.length > 0
            y: page.sel * page.step
            width: parent.width
            height: page.rowH
            Behavior on y {
                enabled: page.active && root.live
                NumberAnimation {
                    duration: Theme.quick
                    easing.type: Easing.OutCubic
                    onRunningChanged: backend.anim("focus", running)
                }
            }
            Rectangle {
                x: -6 * page.u
                y: x
                width: parent.width + 12 * page.u
                height: parent.height + 12 * page.u
                radius: 24 * page.u
                color: "transparent"
                border.width: 6 * page.u
                border.color: Theme.ring
            }
            Rectangle {
                anchors.fill: parent
                radius: 18 * page.u
                color: Theme.raised
                border.width: 5 * page.u
                border.color: Theme.ground
            }
        }

        Repeater {
            model: page.actions
            delegate: Item {
                required property int index
                required property string modelData
                objectName: "pageButton"
                y: index * page.step
                width: buttons.width
                height: page.rowH
                Text {
                    x: 31 * page.u
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width - 62 * page.u
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: parent.modelData
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 30 * page.u
                }
            }
        }
    }

    // The facts, then the notes, down to the floor and no further: a long
    // address, many network domains and several notes can't all fit. A
    // line that would cross it isn't drawn, nor anything after it.
    Column {
        id: details
        objectName: "details"
        x: 720 * page.u
        y: page.below + 22 * page.u  // the first line level with the first button's words
        width: page.width - x - page.edge
        spacing: 14 * page.u
        readonly property real room: page.floor - y

        Repeater {
            model: page.info.facts || []
            delegate: Item {
                required property var modelData
                width: details.width
                height: Math.max(label.height, value.height)
                opacity: y + height <= details.room ? 1 : 0
                Text {
                    id: label
                    width: 200 * page.u
                    textFormat: Text.PlainText
                    text: parent.modelData.label
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 28 * page.u
                    elide: Text.ElideRight
                }
                Text {
                    id: value
                    x: 220 * page.u
                    width: parent.width - x
                    textFormat: Text.PlainText
                    text: parent.modelData.value
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * page.u
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                }
            }
        }

        Item { width: 1; height: 12 * page.u; visible: (page.info.notes || []).length > 0 }

        Repeater {
            model: page.info.notes || []
            delegate: Text {
                required property string modelData
                width: details.width
                opacity: y + height <= details.room ? 1 : 0
                textFormat: Text.PlainText
                text: modelData
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * page.u
                wrapMode: Text.Wrap
                maximumLineCount: 3
                elide: Text.ElideRight
            }
        }
    }
}
