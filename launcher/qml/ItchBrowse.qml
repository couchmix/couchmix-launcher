// Browse itch.io: two TV-readable tabs (Couchmix Picks & Your itch.io Library).
import QtQuick

Fader {
    id: browse
    readonly property real u: root.u
    readonly property var info: backend.itch || ({})
    readonly property var games: info.games || []
    readonly property string tab: info.tab || "picks"
    readonly property int sel: info.focus || 0
    readonly property int firstRow: info.row || 0
    readonly property int cols: info.cols || 5
    readonly property real edge: surface.contentInset
    readonly property real tile: Math.min((width - 2 * edge - (cols - 1) * gap) / cols,
                                          (height - 120 * u - surface.padding - gridTop - gap) / 2)
    readonly property real columnPitch: cols > 1 ? (width - 2 * edge - tile) / (cols - 1) : 0
    readonly property real gap: 40 * u
    readonly property real pitch: tile + gap
    readonly property real gridTop: status.y + (status.height > 0 ? status.height + 20 * u : 0)

    WidePane {
        id: surface
        contentBottom: gridView.visible ? browse.gridTop + gridView.restingHeight : status.y + status.height
    }

    PaneHeading {
        pane: surface
        text: "From itch.io"
    }

    Row {
        objectName: "itchTabs"
        x: browse.edge
        y: 224 * browse.u
        spacing: 24 * browse.u

        Repeater {
            model: [
                { id: "picks", label: "Couchmix Picks" },
                { id: "library", label: "Your itch.io Library" }
            ]
            delegate: Rectangle {
                required property var modelData
                readonly property bool current: browse.tab === modelData.id
                height: 56 * browse.u
                width: tabLabel.implicitWidth + 44 * browse.u
                radius: 28 * browse.u
                color: current ? Theme.focusTint : Theme.raised
                Text {
                    id: tabLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: modelData.label
                    color: current ? Theme.focusText : Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * browse.u
                }
            }
        }
    }

    Column {
        id: status
        x: browse.edge
        y: 310 * browse.u
        width: browse.width - 2 * x
        spacing: 20 * browse.u

        Text {
            visible: browse.info.loading === true
            anchors.horizontalCenter: parent.horizontalCenter
            textFormat: Text.PlainText
            text: "Loading from itch.io..."
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 34 * browse.u
        }

        Text {
            visible: !browse.info.loading && (browse.info.error || "") !== ""
            anchors.horizontalCenter: parent.horizontalCenter
            width: browse.width - 2 * browse.edge
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: browse.info.error || ""
            maximumLineCount: 2
            elide: Text.ElideRight
            color: Theme.coral
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * browse.u
        }

        Column {
            visible: !browse.info.loading && browse.tab === "library" && browse.info.linked !== true
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 20 * browse.u
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                textFormat: Text.PlainText
                text: "Connect your itch.io account to see games you own."
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 34 * browse.u
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                textFormat: Text.PlainText
                text: "Press A to link with a QR code."
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 30 * browse.u
            }
        }

        Text {
            visible: !browse.info.loading && (browse.info.error || "") === ""
                     && browse.games.length === 0
                     && (browse.tab === "picks" || browse.info.linked === true)
            anchors.horizontalCenter: parent.horizontalCenter
            width: browse.width - 2 * browse.edge
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: browse.tab === "library"
                  ? "No owned games found in your itch.io library yet."
                  : "No games in Couchmix Picks right now."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * browse.u
        }
    }

    Item {
        id: gridView
        visible: !browse.info.loading && browse.games.length > 0
                 && (browse.tab === "picks" || browse.info.linked === true)
        x: 0
        y: browse.gridTop - 20 * browse.u
        width: browse.width
        readonly property int rows: Math.min(2, Math.ceil(browse.games.length / browse.cols) - browse.firstRow)
        readonly property real restingHeight: Math.max(0, rows * browse.pitch - browse.gap)
        height: restingHeight + 40 * browse.u
        clip: true

        Item {
            y: 20 * browse.u - browse.firstRow * browse.pitch
            width: parent.width

            Repeater {
                model: browse.games
                delegate: Tile {
                    required property int index
                    required property var modelData
                    readonly property int r: Math.floor(index / browse.cols)
                    readonly property int c: index % browse.cols
                    readonly property bool focused: index === browse.sel

                    objectName: "itchTile"
                    kind: "game"
                    name: modelData.name || ""
                    badge: modelData.badge || ""
                    brief: modelData.badge || ""
                    tone: modelData.tone || "muted"
                    cover: modelData.cover || ({})
                    compact: true
                    target: focused ? browse.tile + 18 * browse.u : browse.tile
                    side: browse.tile + 18 * browse.u
                    x: browse.edge + c * browse.columnPitch - (size - browse.tile) / 2
                    y: r * browse.pitch - (size - browse.tile) / 2
                    ring: focused && !root.modalOpen
                    visible: r >= browse.firstRow && r <= browse.firstRow + 2
                }
            }
        }
    }
}
