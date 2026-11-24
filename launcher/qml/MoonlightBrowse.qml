// Browse paired Sunshine PCs & apps (Milestone 023):
// multi-PC host switcher, active session highlight, and 5-column app grid
// with cached box art, Play Now, Pin/Unpin, and Refresh.
import QtQuick

Fader {
    id: browse
    readonly property real u: root.u
    readonly property var info: backend.moonlightBrowse || ({})
    readonly property var hosts: info.hosts || []
    readonly property var apps: info.apps || []
    readonly property int sel: info.focus || 0
    readonly property int firstRow: info.row || 0
    readonly property int cols: info.cols || 5
    readonly property real edge: surface.contentInset
    readonly property real gap: 40 * u
    readonly property real activeBannerH: activeBanner.visible ? activeBanner.height + 16 * u : 0
    readonly property real statusTop: 300 * u + activeBannerH
    readonly property real gridTop: statusTop + (status.height > 0 ? status.height + 20 * u : 0)
    readonly property real tile: Math.min((width - 2 * edge - (cols - 1) * gap) / cols,
                                          (height - 120 * u - surface.padding - gridTop - gap) / 2)
    readonly property real columnPitch: cols > 1 ? (width - 2 * edge - tile) / (cols - 1) : 0
    readonly property real pitch: tile + gap

    WidePane {
        id: surface
        contentBottom: gridView.visible ? browse.gridTop + gridView.restingHeight : status.y + status.height
    }

    PaneHeading {
        pane: surface
        text: "Stream from PC"
    }

    // Host switcher bar (pills for each paired PC, showing live status).
    Row {
        id: hostRow
        objectName: "moonlightHosts"
        x: browse.edge
        y: 224 * browse.u
        spacing: 20 * browse.u

        Repeater {
            model: browse.hosts
            delegate: Rectangle {
                required property var modelData
                readonly property bool current: modelData.selected === true
                height: 56 * browse.u
                width: hostLabel.implicitWidth + 44 * browse.u
                radius: 28 * browse.u
                color: current ? Theme.focusTint : Theme.raised

                Text {
                    id: hostLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: modelData.name + (modelData.status ? (" · " + modelData.status) : "")
                    color: current ? Theme.focusText : Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 26 * browse.u
                }
            }
        }
    }

    // Active session highlight banner when current_game != 0 on the selected PC.
    Rectangle {
        id: activeBanner
        objectName: "moonlightActiveSession"
        visible: (browse.info.currentGame || 0) !== 0 && (browse.info.activeAppName || "") !== ""
        x: browse.edge
        y: 294 * browse.u
        width: Math.min(browse.width - 2 * browse.edge, activeText.implicitWidth + 52 * browse.u)
        height: 52 * browse.u
        radius: 26 * browse.u
        color: Theme.glassRow

        Text {
            id: activeText
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: "Active session on " + (browse.info.hostName || "PC") + ": " + (browse.info.activeAppName || "")
            color: Theme.accent
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 26 * browse.u
        }
    }

    Column {
        id: status
        x: browse.edge
        y: browse.statusTop
        width: browse.width - 2 * x
        spacing: 20 * browse.u

        Text {
            visible: browse.info.loading === true
            anchors.horizontalCenter: parent.horizontalCenter
            textFormat: Text.PlainText
            text: "Loading apps from " + (browse.info.hostName || "your PC") + "..."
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
            visible: !browse.info.loading && (browse.info.error || "") === "" && browse.apps.length === 0
            anchors.horizontalCenter: parent.horizontalCenter
            width: browse.width - 2 * browse.edge
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: browse.hosts.length === 0
                  ? "No paired PCs yet. Press A to pair a PC."
                  : "No apps reported by Sunshine yet. Press Y to refresh."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * browse.u
        }
    }

    Item {
        id: gridView
        visible: !browse.info.loading && browse.apps.length > 0
        x: 0
        y: browse.gridTop - 20 * browse.u
        width: browse.width
        readonly property int rows: Math.min(2, Math.ceil(browse.apps.length / browse.cols) - browse.firstRow)
        readonly property real restingHeight: Math.max(0, rows * browse.pitch - browse.gap)
        height: restingHeight + 40 * browse.u
        clip: true

        Item {
            y: 20 * browse.u - browse.firstRow * browse.pitch
            width: parent.width

            Repeater {
                model: browse.apps
                delegate: Tile {
                    required property int index
                    required property var modelData
                    readonly property int r: Math.floor(index / browse.cols)
                    readonly property int c: index % browse.cols
                    readonly property bool focused: index === browse.sel

                    objectName: "moonlightTile"
                    kind: "game"
                    name: modelData.name || ""
                    badge: modelData.badge || ""
                    brief: modelData.badge || ""
                    tone: modelData.tone || "muted"
                    icon: modelData.icon || ""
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
