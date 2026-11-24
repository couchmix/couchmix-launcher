// Discover Catalogs: three TV-readable tabs (PortMaster, Homebrew Hub, TIC-80 Surf).
import QtQuick

Fader {
    id: browse
    readonly property real u: root.u
    readonly property var info: backend.catalog || ({})
    readonly property var games: info.games || []
    readonly property var tabs: info.tabs || [
        { id: "portmaster", label: "PortMaster" },
        { id: "homebrew_hub", label: "Homebrew Hub" },
        { id: "tic80_surf", label: "TIC-80 Surf" }
    ]
    readonly property string tab: info.tab || "portmaster"
    readonly property bool tabsFocused: info.tabs_focused === true
    readonly property int sel: info.focus || 0
    readonly property int firstRow: info.row || 0
    readonly property int cols: info.cols || 5
    readonly property var focusedGame: (games.length > 0 && sel >= 0 && sel < games.length) ? games[sel] : null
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
        text: "Discover Catalogs"
    }

    Row {
        objectName: "catalogTabs"
        x: browse.edge
        y: 224 * browse.u
        spacing: 24 * browse.u

        Repeater {
            model: browse.tabs
            delegate: Rectangle {
                id: tabPill
                required property var modelData
                readonly property bool current: browse.tab === modelData.id
                readonly property bool focused: current && browse.tabsFocused && !root.modalOpen
                transform: FocusLift { item: tabPill; selected: tabPill.focused }
                height: 56 * browse.u
                width: tabLabel.implicitWidth + 44 * browse.u
                radius: 28 * browse.u
                color: current ? Theme.focusTint : Theme.raised
                border.width: focused ? 3 * browse.u : 0
                border.color: Theme.ring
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
        y: 300 * browse.u
        width: browse.width - 2 * x
        spacing: 14 * browse.u

        Row {
            visible: !browse.info.loading && browse.focusedGame !== null
            spacing: 16 * browse.u
            Text {
                width: Math.min(implicitWidth, status.width - 360 * browse.u)
                textFormat: Text.PlainText
                text: browse.focusedGame
                      ? (browse.focusedGame.name
                         + (browse.focusedGame.creator ? (" · " + browse.focusedGame.creator) : ""))
                      : ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 26 * browse.u
                elide: Text.ElideRight
            }
            Rectangle {
                visible: browse.focusedGame !== null && browse.focusedGame.needs_data === true
                height: 36 * browse.u
                width: byodText.implicitWidth + 24 * browse.u
                radius: 18 * browse.u
                color: Theme.raised
                Text {
                    id: byodText
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: "BYOD Data Required"
                    color: Theme.accent
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 22 * browse.u
                }
            }
            Rectangle {
                visible: browse.focusedGame !== null && browse.focusedGame.needs_data !== true
                         && (browse.focusedGame.runtime_label || "") !== ""
                height: 36 * browse.u
                width: readyText.implicitWidth + 24 * browse.u
                radius: 18 * browse.u
                color: Theme.raised
                Text {
                    id: readyText
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: "Ready to run · " + (browse.focusedGame ? (browse.focusedGame.runtime_label || "") : "")
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 22 * browse.u
                }
            }
        }

        Text {
            visible: browse.info.loading === true
            anchors.horizontalCenter: parent.horizontalCenter
            textFormat: Text.PlainText
            text: "Loading catalog..."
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

        Text {
            visible: !browse.info.loading && (browse.info.error || "") === ""
                     && browse.games.length === 0
            anchors.horizontalCenter: parent.horizontalCenter
            width: browse.width - 2 * browse.edge
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: "No games in this catalog right now."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * browse.u
        }
    }

    Item {
        id: gridView
        visible: !browse.info.loading && browse.games.length > 0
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
                    readonly property bool focused: !browse.tabsFocused && index === browse.sel

                    objectName: "catalogTile"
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
