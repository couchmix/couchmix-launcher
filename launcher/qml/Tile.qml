// One tile, as the mockups' tile(): a game's generated cover with its name
// at the bottom, or a plain tile (All games, Add a game) with its icon.
// Square, its corners rounded at 8% of its side. A badge only when
// something's off (downloading, not installed, can't be played) or for
// the suspended game, and a bar along the bottom while it downloads.
//
// size is the side now (animated by the screen), target the side it's
// heading for: the name and the icon are laid out for target and scaled
// on the way, so a tile that grows lays out no text. The cover is drawn
// once, at side, and scaled.
import QtQuick

Item {
    id: tile
    property real size: target
    property real target: 368 * u
    property real side: target  // the cover's drawn size: the largest it's shown at
    property string kind
    property string name
    property string badge
    property string brief
    property string tone
    property string icon
    property real progress: -2
    property var cover: ({})
    property bool compact: false  // All games: shorter badges
    property real detailOpacity: 1
    property bool ring: false
    readonly property real u: root.u
    readonly property bool art: kind === "game" || kind === "cart"
    readonly property real s: size / u  // the side in the mockups' pixels
    readonly property real t: target / u
    readonly property real radius: size * 0.08
    readonly property real pad: Math.round(s * 0.075) * u
    readonly property real k: size / target

    width: size
    height: size
    // Home and All games already size the tile on focus entry.
    transform: FocusLift {
        item: tile
        selected: tile.ring
        gain: 0
        pulseGain: root.focusPulseAmount
    }

    // The tile's colour, or the cover (which brings its own).
    Rectangle {
        anchors.fill: parent
        visible: !tile.art
        radius: tile.radius
        color: Theme.raised
    }

    Cover {
        visible: tile.art
        width: tile.side
        height: tile.side
        scale: tile.size / tile.side
        transformOrigin: Item.TopLeft
        spec: tile.art ? tile.cover : ({})
        shadeTitle: tile.name !== ""
        detailOpacity: tile.detailOpacity
        progress: tile.progress
        trackHeight: 12 * tile.u / Math.max(scale, 0.001)
    }

    // A plain tile's icon, at its top left: 26% of the side.
    Icon {
        visible: !tile.art
        x: tile.pad
        y: tile.pad
        width: Math.round(tile.t * 0.26) * tile.u
        height: width
        scale: tile.k
        transformOrigin: Item.TopLeft
        path: tile.kind === "all" ? Theme.icons.all : tile.kind === "add" ? Theme.icons.add : ""
        color: Theme.text
        stroke: 1.6
    }

    // The name, on the bottom row the cover leaves clear: bold, a line
    // 1.1 high whose bottom sits 7% of the side up (24 px at least).
    Text {
        id: label
        opacity: tile.detailOpacity
        readonly property real px: Math.max(28, Math.round(tile.t * 0.095)) * tile.u
        readonly property real lift: Math.max(24, Math.round(tile.s * 0.07)) * tile.u
        x: tile.pad
        y: tile.size - lift - 0.55 * px * tile.k - height / 2
        width: (tile.size - 2 * tile.pad) / tile.k
        scale: tile.k
        transformOrigin: Item.Left
        elide: Text.ElideRight
        maximumLineCount: 1
        textFormat: Text.PlainText
        text: tile.name
        color: tile.art ? (tile.cover.title || Theme.text) : Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: px
        font.letterSpacing: -0.01 * px
    }

    // The badge: on the ground's colour, at the top left.
    Rectangle {
        id: badge
        opacity: tile.detailOpacity
        objectName: "tileBadge"
        readonly property real inset: Math.max(14, Math.round(tile.s * 0.035)) * tile.u
        // All games' smaller tiles: a download with no percentage yet is
        // its icon alone, in a disc.
        readonly property string words: tile.compact ? tile.brief : tile.badge
        readonly property bool bare: words === ""
        visible: tile.badge !== ""
        x: inset
        y: inset
        height: 52 * tile.u
        // 14 px, the icon, 10 px, the words, 20 px.
        width: bare ? height : Math.min(tile.size - 2 * inset, badgeText.implicitWidth + 70 * tile.u)
        radius: height / 2
        color: Theme.ground

        Icon {
            x: badge.bare ? (badge.height - width) / 2 : 14 * tile.u
            anchors.verticalCenter: parent.verticalCenter
            width: 26 * tile.u
            height: width
            path: Theme.icons[tile.icon] || ""
            color: Theme.tone(tile.tone)
            stroke: 2.4
        }
        Text {
            id: badgeText
            x: 50 * tile.u
            anchors.verticalCenter: parent.verticalCenter
            width: badge.width - 70 * tile.u
            elide: Text.ElideRight
            visible: !badge.bare
            textFormat: Text.PlainText
            text: badge.words
            color: Theme.tone(tile.tone)
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * tile.u
        }
    }
}
