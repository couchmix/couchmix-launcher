// One tile: a game's cover (its own art, or a generated one) with its name
// at the bottom, or the library shortcut.
// Square, its corners rounded at 8% of its side. A badge only when
// something's off (downloading, not installed, can't be played) or for
// the suspended game. A ring around the download arrow shows progress.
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
    property string readiness
    property string icon
    property real progress: -2
    property var cover: ({})
    property real detailOpacity: 1
    property bool ring: false
    readonly property real u: root.u
    readonly property bool art: kind === "game"
    readonly property real s: size / u  // the side in 1080p pixels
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
        path: tile.kind === "all" ? Theme.icons.all : ""
        color: Theme.text
        stroke: 1.6
    }

    // The name, on the bottom row the cover leaves clear: bold, a line
    // 1.1 high whose bottom sits 7% of the side up (24 px at least).
    Text {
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

    Rectangle {
        visible: tile.readiness !== ""
        opacity: tile.detailOpacity
        objectName: "tileController"
        anchors.right: parent.right
        anchors.rightMargin: badge.inset
        y: badge.inset
        width: height
        height: badge.height
        radius: height / 2
        color: Theme.ground
        Accessible.role: Accessible.StaticText
        Accessible.name: tile.readiness
        Icon {
            anchors.centerIn: parent
            width: 30 * tile.u
            height: width
            path: Theme.icons.pad
            color: Theme.text
        }
    }

    // The badge: on the ground's colour, at the top left.
    Rectangle {
        id: badge
        opacity: tile.detailOpacity
        objectName: "tileBadge"
        readonly property real inset: Math.max(14, Math.round(tile.s * 0.035)) * tile.u
        readonly property bool downloading: tile.progress >= -1
        readonly property color ink: downloading ? Theme.focusTint : Theme.tone(tile.tone)
        readonly property string words: downloading ? "" : tile.brief
        readonly property bool bare: words === ""
        visible: tile.badge !== ""
        x: inset
        y: inset
        height: 52 * tile.u
        // 14 px, the icon, 10 px, the words, 20 px.
        width: bare ? height : Math.min(tile.size - 2 * inset - (tile.readiness ? height + 4 * tile.u : 0),
                                        badgeText.implicitWidth + 70 * tile.u)
        radius: height / 2
        color: downloading ? Theme.focusText : Theme.ground
        Accessible.role: downloading ? Accessible.ProgressBar : Accessible.StaticText
        Accessible.name: tile.badge

        Loader {
            anchors.fill: parent
            active: badge.visible && badge.downloading
            sourceComponent: DownloadRing {
                progress: tile.progress
                ink: badge.ink
            }
        }

        Icon {
            x: badge.bare ? (badge.height - width) / 2 : 14 * tile.u
            anchors.verticalCenter: parent.verticalCenter
            width: 26 * tile.u
            height: width
            path: Theme.icons[tile.icon] || ""
            color: badge.ink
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
            color: badge.ink
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * tile.u
        }
    }
}
