// All games: the whole library as a grid, recently played first, then Add a
// game. Six tiles per row. Scroll a row at a time, leaving a quarter of
// the next row visible. Hide badges on that row until it scrolls into view.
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
    readonly property real edge: surface.contentInset
    readonly property real rowTop: surface.contentTop
    // The grid's window: from the top of the enlarged tile on the first row
    // to a quarter of the way into the third.
    readonly property real peek: Math.round(tile / u / 4) * u
    readonly property real focusInset: grow + 18 * u
    readonly property real viewTop: rowTop - focusInset
    readonly property int lastVisibleRow: Math.max(0, rowOf(tiles.count - 1) - firstRow)
    readonly property real lastTileBottom: rowTop + lastVisibleRow * pitch + tile
    readonly property real peekBottom: rowTop + 2 * pitch + peek
    readonly property real viewBottom: Math.min(peekBottom, lastTileBottom + focusInset)

    function colOf(i) { return i % cols }
    function rowOf(i) { return Math.floor(i / cols) }

    readonly property alias surfaceItem: surface

    WidePane {
        id: surface
        sharedGlass: true
        contentBottom: Math.min(all.peekBottom, all.lastTileBottom)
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
                    badge: peeking ? "" : (model.badge || "")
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

    Row {
        id: actionBar
        objectName: "allActions"
        readonly property var pills: (backend.allGames.actions || []).concat(backend.allGames.extra_actions || [])
        visible: !all.menuOpen && pills.length > 0
        x: all.edge
        y: parent.height - (48 + 56) * all.u
        height: 56 * all.u
        spacing: 12 * all.u

        Repeater {
            model: actionBar.pills
            delegate: Rectangle {
                required property var modelData
                height: 46 * all.u
                width: actionRow.implicitWidth + 26 * all.u
                anchors.verticalCenter: parent.verticalCenter
                radius: 23 * all.u
                color: Theme.raised

                Row {
                    id: actionRow
                    anchors.centerIn: parent
                    spacing: 8 * all.u

                    Rectangle {
                        height: 28 * all.u
                        width: Math.max(28 * all.u, glyphText.implicitWidth + 12 * all.u)
                        anchors.verticalCenter: parent.verticalCenter
                        radius: 14 * all.u
                        color: Theme.ground
                        Text {
                            id: glyphText
                            anchors.centerIn: parent
                            textFormat: Text.PlainText
                            text: modelData.glyph || ""
                            color: Theme.accent
                            font.family: Theme.sans
                            font.weight: Theme.bold
                            font.pixelSize: 18 * all.u
                        }
                    }

                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: modelData.label || ""
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 21 * all.u
                    }
                }
            }
        }
    }
}
