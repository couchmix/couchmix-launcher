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
    readonly property real edge: 120 * u
    readonly property real tile: 296 * u
    readonly property real gap: 40 * u
    readonly property real pitch: tile + gap
    readonly property real gridTop: 310 * u

    RoomGlass {
        x: browse.edge - padding
        y: 152 * browse.u - padding
        width: browse.width - 2 * x
        height: 830 * browse.u + 2 * padding
    }

    Text {
        x: browse.edge
        y: 152 * browse.u
        textFormat: Text.PlainText
        text: "From itch.io"
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 48 * browse.u
        font.letterSpacing: -0.48 * browse.u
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

    Text {
        visible: browse.info.loading === true
        anchors.centerIn: parent
        textFormat: Text.PlainText
        text: "Loading from itch.io..."
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 34 * browse.u
    }

    Text {
        visible: !browse.info.loading && (browse.info.error || "") !== ""
        anchors.centerIn: parent
        width: browse.width - 2 * browse.edge
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
        text: browse.info.error || ""
        color: Theme.coral
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 32 * browse.u
    }

    Column {
        visible: !browse.info.loading && browse.tab === "library" && browse.info.linked !== true
        anchors.centerIn: parent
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
        anchors.centerIn: parent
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

    Item {
        visible: !browse.info.loading && browse.games.length > 0
        x: 0
        y: browse.gridTop - 20 * browse.u
        width: browse.width
        height: 680 * browse.u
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
                    x: browse.edge + c * browse.pitch - (size - browse.tile) / 2
                    y: r * browse.pitch - (size - browse.tile) / 2
                    ring: focused && !root.modalOpen
                    visible: r >= browse.firstRow && r <= browse.firstRow + 2
                }
            }
        }
    }
}
