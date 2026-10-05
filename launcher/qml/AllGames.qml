// All games: the whole library as a grid, recently played first, then Add a
// game. As the mockup: six across, 246 px tiles 40 px apart from 120 px in
// and 290 px down; the focused tile grows 10 px on every side. Two rows
// show; the grid scrolls a row at a time to keep the focus in them
// (backend.allGames.row).
import QtQuick

Fader {
    id: all

    readonly property real u: root.u
    readonly property int sel: backend.allGames.focus || 0
    readonly property int firstRow: backend.allGames.row || 0
    readonly property bool ringOn: backend.allGames.ring === true
    readonly property var opts: backend.options
    readonly property bool menuOpen: opts.on === "all"
    readonly property bool animate: active && root.live
    readonly property int cols: 6
    readonly property real tile: 246 * u
    readonly property real grow: 10 * u
    readonly property real gap: 40 * u
    readonly property real edge: 120 * u
    readonly property real rowTop: 290 * u

    function colOf(i) { return i % cols }
    function rowOf(i) { return Math.floor(i / cols) }

    // The heading's line is 1.1 high, from 160 px down; the sort order sits
    // on its baseline.
    Text {
        x: all.edge
        y: (160 + 0.55 * 48) * all.u - height / 2
        text: "All games"
        color: Theme.text
        font.family: Theme.sans
        font.weight: Font.Bold
        font.pixelSize: 48 * all.u
        font.letterSpacing: -0.48 * all.u
    }

    Row {
        anchors.right: parent.right
        anchors.rightMargin: all.edge
        y: 176.6 * all.u
        spacing: 12 * all.u
        Icon {
            anchors.verticalCenter: parent.verticalCenter
            width: 28 * all.u
            height: width
            path: Theme.icons.sort
            color: Theme.muted
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: "Recently played"
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Font.Medium
            font.pixelSize: 28 * all.u
        }
    }

    Repeater {
        model: backend.allTiles

        delegate: Tile {
            id: t
            required property int index
            required property var model
            readonly property bool focused: index === all.sel
            readonly property int rowShown: all.rowOf(index) - all.firstRow

            objectName: "allTile"
            kind: model.kind
            name: model.name
            badge: model.badge
            brief: model.brief
            tone: model.tone
            icon: model.icon
            progress: model.progress
            cover: model.cover
            compact: true
            target: focused ? all.tile + 2 * all.grow : all.tile
            side: all.tile + 2 * all.grow
            x: all.edge + all.colOf(index) * (all.tile + all.gap) - (size - all.tile) / 2
            y: all.rowTop + rowShown * (all.tile + all.gap) - (size - all.tile) / 2
            visible: rowShown >= 0 && rowShown < 2
            z: focused && all.menuOpen ? 2 : 0
            ring: focused && all.ringOn

            Behavior on size {
                enabled: all.animate
                NumberAnimation { id: grow; duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
            }
            Component.onDestruction: if (grow.running) backend.anim("focus", false)
        }
    }

    Rectangle {
        anchors.fill: parent
        z: 1
        visible: all.menuOpen
        color: Theme.scrim
    }
    OptionsMenu {
        id: menu
        objectName: "allOptions"
        readonly property int col: all.colOf(all.sel)
        readonly property real tileLeft: all.edge + col * (all.tile + all.gap) - all.grow
        readonly property real tileTop: all.rowTop + (all.rowOf(all.sel) - all.firstRow) * (all.tile + all.gap) - all.grow
        z: 3
        visible: all.menuOpen
        // Beside its tile: to the right, or to the left near the edge.
        x: col < all.cols - 2 ? tileLeft + all.tile + 2 * all.grow + 40 * all.u : tileLeft - width - 40 * all.u
        y: Math.min(tileTop, parent.height - height - 140 * all.u)
        items: all.opts.items || []
        current: all.opts.focus || 0
    }
}
