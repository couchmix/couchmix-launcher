// All games: the whole library as a grid, recently played first, then Add a
// game. As the mockup: six across, 246 px tiles 40 px apart from 120 px in
// and 290 px down; the focused tile grows 10 px on every side. Two whole
// rows show, as the mockup draws them, over plain ground: the grid slides
// a row at a time to keep the focus in the two (backend.allGames.row),
// under a clip from the enlarged tile's top. The next row peeks in under
// them, its top quarter in view, so it's plain there's more (milestone
// 015: the user couldn't find a game below the first two rows). Its
// badges wait until it's in view: the clip would cut through them.
//
// Options on a game dims everything but its tile, as on home, and opens
// its menu beside it.
import QtQuick

Fader {
    id: all

    readonly property real u: root.u
    readonly property var opts: backend.options
    readonly property bool menuOpen: opts.on === "all"
    readonly property int sel: menuOpen && opts.index !== undefined ? opts.index : (backend.allGames.focus || 0)
    readonly property int firstRow: backend.allGames.row || 0
    readonly property bool ringOn: backend.allGames.ring === true
    readonly property bool animate: active && root.live
    readonly property int cols: 6
    readonly property real tile: 246 * u
    readonly property real grow: 10 * u
    readonly property real gap: 40 * u
    readonly property real pitch: tile + gap
    readonly property real edge: 120 * u
    readonly property real rowTop: 290 * u
    // The grid's window: from the top of the enlarged tile on the first row
    // to a quarter of the way into the third.
    readonly property real peek: Math.round(tile / u / 4) * u
    readonly property real focusInset: grow + 18 * u
    readonly property real viewTop: rowTop - focusInset
    readonly property int lastVisibleRow: Math.max(0, rowOf(tiles.count - 1) - firstRow)
    readonly property real viewBottom: rowTop + Math.min(2 * pitch + peek,
                                                         lastVisibleRow * pitch + tile + focusInset)

    function colOf(i) { return i % cols }
    function rowOf(i) { return Math.floor(i / cols) }

    // The heading's line is 1.1 high, from 160 px down; the sort order sits
    // on its baseline.
    RoomGlass {
        x: all.edge - all.focusInset - padding
        y: heading.y - padding
        width: all.width - 2 * x
        height: all.viewBottom + padding - y
    }

    Text {
        id: heading
        x: all.edge - all.focusInset
        y: (160 + 0.55 * 48) * all.u - height / 2
        textFormat: Text.PlainText
        text: "All games"
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 48 * all.u
        font.letterSpacing: -0.48 * all.u
    }

    Row {
        objectName: "allSort"
        anchors.right: parent.right
        anchors.rightMargin: all.edge - all.focusInset
        y: 172.6 * all.u
        spacing: 12 * all.u
        Icon {
            anchors.verticalCenter: parent.verticalCenter
            width: 28 * all.u
            height: width
            path: Theme.icons.sort
            color: Theme.text
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            textFormat: Text.PlainText
            text: "Recently played"
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * all.u
        }
    }

    // Keep the selected game clear above the menu backdrop.
    ModalBackdrop {
        z: 1
        visible: all.menuOpen
    }

    Item {
        id: view
        objectName: "allView"
        y: all.viewTop
        width: all.width
        height: all.viewBottom - all.viewTop
        clip: true
        z: all.menuOpen ? 2 : 0

        Item {
            id: grid
            y: all.rowTop - all.viewTop - all.firstRow * all.pitch
            width: view.width

            Behavior on y {
                enabled: all.animate
                NumberAnimation { id: slide; duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
            }

            Repeater {
                id: tiles
                model: backend.allTiles

                delegate: Tile {
                    id: t
                    required property int index
                    required property var model
                    readonly property bool focused: root.tabFocus === "" && index === all.sel
                    readonly property int r: all.rowOf(index)
                    readonly property bool peeking: r === all.firstRow + 2

                    objectName: "allTile"
                    kind: model.kind
                    name: model.name
                    badge: peeking ? "" : model.badge
                    brief: model.brief
                    tone: model.tone
                    icon: model.icon
                    progress: model.progress
                    cover: model.cover
                    compact: true
                    target: focused ? all.tile + 2 * all.grow : all.tile
                    side: all.tile + 2 * all.grow
                    x: all.edge + all.colOf(index) * all.pitch - (size - all.tile) / 2
                    y: r * all.pitch - (size - all.tile) / 2
                    // The two rows in view and the one peeking in; while
                    // the grid slides, the row on its way out too.
                    visible: r >= all.firstRow - (slide.running ? 1 : 0) && r <= all.firstRow + (slide.running ? 3 : 2)
                    z: focused && all.menuOpen ? 2 : 0
                    opacity: all.menuOpen && !focused ? 0.22 : 1
                    ring: focused && all.ringOn

                    Behavior on size {
                        enabled: all.animate
                        NumberAnimation {
                            id: grow
                            duration: t.ring ? 320 : Theme.quick
                            easing.type: t.ring ? Easing.OutBack : Easing.OutCubic
                            easing.overshoot: 1.25
                            onRunningChanged: backend.anim("focus", running)
                        }
                    }
                    Component.onDestruction: if (grow.running) backend.anim("focus", false)
                }
            }
        }
    }

    OptionsMenu {
        id: menu
        objectName: "allOptions"
        readonly property int col: all.colOf(all.sel)
        readonly property real tileLeft: all.edge + col * all.pitch - all.grow
        readonly property real tileRight: tileLeft + all.tile + 2 * all.grow
        readonly property real tileTop: all.rowTop + (all.rowOf(all.sel) - all.firstRow) * all.pitch - all.grow
        z: 3
        visible: all.menuOpen
        // Beside its tile, 40 px off: to the right while it fits inside the
        // margins, else to the left.
        x: tileRight + 40 * all.u + width <= all.width - all.edge ? tileRight + 40 * all.u : tileLeft - width - 40 * all.u
        y: Math.min(tileTop, parent.height - height - 140 * all.u)
        items: all.opts.items || []
        current: all.opts.focus || 0
    }
}
