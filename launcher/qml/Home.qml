// Home: one row, the suspended game first, then recently played games,
// then All games. Nothing under the row. As the mockups' row(): the
// selected tile is 520 px and sits at the left margin, the rest are 368 px,
// 40 px apart, running off the right edge, all centred 548 px down. Moving
// along the row slides it (150 ms), the old tile shrinking as the new one
// grows. The focus ring is on the selected tile while the row has the
// focus (not the top bar, nor the Options menu).
//
// Options on a game dims everything but its tile under the ground's scrim
// and opens its menu beside it, at its top.
//
// Up to the top bar's avatar or gear, the selected tile goes back to the
// others' size, with no ring: only what A presses is highlighted. Down
// again, it grows back (milestone 015).
import QtQuick

Fader {
    id: home

    readonly property real u: root.u
    readonly property var opts: backend.options
    readonly property bool menuOpen: opts.on === "home"
    readonly property int sel: menuOpen && opts.index !== undefined ? opts.index : (backend.home.focus || 0)
    readonly property bool ringOn: backend.home.ring === true
    readonly property bool barOn: (backend.home.bar || "") !== ""
    readonly property bool animate: active && root.live
    readonly property real big: 520 * u
    readonly property real small: 368 * u
    readonly property real lead: barOn ? small : big  // the selected tile's side now
    readonly property real gap: 40 * u
    readonly property real edge: 120 * u
    readonly property real mid: 548 * u

    function tileX(i) {
        if (i === sel)
            return edge
        if (i > sel)
            return edge + lead + gap + (i - sel - 1) * (small + gap)
        return edge - (sel - i) * (small + gap)
    }

    Text {
        x: home.edge
        y: 158 * home.u
        textFormat: Text.PlainText
        text: "Game library"
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 74 * home.u
        font.letterSpacing: -3 * home.u
    }

    Row {
        x: home.edge
        y: home.mid + home.big / 2 + 62 * home.u
        spacing: 9 * home.u
        Repeater {
            model: row.count
            Rectangle {
                required property int index
                width: (index === home.sel ? 52 : 16) * home.u
                height: 7 * home.u
                radius: height / 2
                color: index === home.sel ? Theme.ring : Theme.muted
            }
        }
    }

    Repeater {
        id: row
        objectName: "homeRow"
        model: backend.rowTiles

        delegate: Tile {
            id: t
            required property int index
            required property var model
            readonly property bool selected: index === home.sel

            objectName: "homeTile"
            kind: model.kind
            name: model.name
            badge: model.badge
            brief: model.brief
            tone: model.tone
            icon: model.icon
            progress: model.progress
            cover: model.cover
            target: selected ? home.lead : home.small
            side: home.big
            x: home.tileX(index)
            y: home.mid - size / 2
            z: selected && home.menuOpen ? 2 : 0
            ring: selected && home.ringOn
            // Off the screen: not drawn.
            visible: x < home.width && x + size > 0

            Behavior on size {
                enabled: home.animate
                NumberAnimation { id: grow; duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
            }
            Behavior on x {
                enabled: home.animate
                NumberAnimation { id: slide; duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
            }
            // A model reset can destroy a tile mid-animation.
            Component.onDestruction: {
                if (grow.running)
                    backend.anim("focus", false)
                if (slide.running)
                    backend.anim("focus", false)
            }
        }
    }

    // The Options menu: home dimmed behind it, its tile kept clear.
    Rectangle {
        anchors.fill: parent
        z: 1
        visible: home.menuOpen
        color: Theme.scrim
    }
    OptionsMenu {
        objectName: "homeOptions"
        z: 3
        visible: home.menuOpen
        x: home.edge + home.big + 40 * home.u
        y: home.mid - home.big / 2
        items: home.opts.items || []
        current: home.opts.focus || 0
    }
}
