// New browsing states use the same shared pane and tile delegates as Library.
import QtQuick

Item {
    id: browse
    readonly property real u: root.u
    readonly property bool catalog: root.screen === "catalog"
    readonly property var info: catalog ? backend.catalog : backend.home.browse || ({})
    readonly property bool search: root.screen === "search"
    readonly property alias surfaceItem: pane
    readonly property real cardsY: (search ? 400 : catalog ? 344 : 310) * u
    readonly property real cardSide: 246 * u
    readonly property real cardGap: 40 * u
    readonly property bool home: root.shelfHome || root.screen === "shelves"
    readonly property bool optionsOpen: home && backend.options.on === "home"
    WidePane {
        id: pane
        sharedGlass: true
        contentBottom: browse.catalog ? catalogDetails.y + catalogDetails.height : browse.home ? browse.height - 80 * u : browse.info.editing && browse.search ? 750 * u : browse.cardsY + 250 * u
    }
    component Label: Text {
        textFormat: Text.PlainText
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 32 * browse.u
    }
    Ringed {
        id: searchField
        visible: browse.search
        x: pane.contentInset
        y: pane.contentTop
        width: pane.width - 2 * pane.padding
        height: 80 * browse.u
        focused: browse.info.field === true && root.tabFocus === "" && (!browse.info.editing || browse.info.keyRow === -1)
        fill: focused ? Theme.focusTint : Theme.glassRow
        Icon {
            x: 27 * browse.u
            anchors.verticalCenter: parent.verticalCenter
            width: 38 * browse.u
            height: width
            path: Theme.icons.search
            color: parent.labelColor
        }
        Label {
            x: 86 * browse.u
            width: parent.width - x - 27 * browse.u
            anchors.verticalCenter: parent.verticalCenter
            text: browse.info.query || "Search games"
            elide: Text.ElideLeft
            color: parent.labelColor
        }
    }
    Label {
        visible: !browse.home && !(browse.search && browse.info.editing)
        x: pane.contentInset
        y: (browse.search ? 320 : 208) * browse.u
        width: pane.width - 2 * pane.padding
        elide: Text.ElideRight
        text: browse.info.title || ""
        font.pixelSize: 44 * browse.u
        font.weight: Theme.bold
    }
    component Cards: Row {
        id: strip
        property var cards: []
        property bool current: false
        property int selectedIndex: browse.info.index ?? 0
        property real detailOpacity: 1
        spacing: browse.cardGap
        Repeater {
            model: strip.cards.length
            delegate: Item {
                id: entry
                readonly property var modelData: strip.cards[index] || ({})
                required property int index
                readonly property bool selected: strip.current && index === strip.selectedIndex && root.tabFocus === "" && !(browse.search && browse.info.field)
                readonly property bool jacket: ["game", "cart"].includes(modelData.kind)
                width: browse.cardSide
                height: width
                Tile {
                    objectName: "shelfTile"
                    parent: browse.optionsOpen && entry.selected ? menuTileSlot : entry
                    visible: entry.jacket
                    anchors.centerIn: parent
                    target: entry.selected ? 258 * browse.u : browse.cardSide
                    kind: entry.modelData.kind
                    ring: entry.selected && !browse.optionsOpen
                    detailOpacity: strip.detailOpacity
                    badge: entry.modelData.badge || ""
                    brief: entry.modelData.brief || ""
                    tone: entry.modelData.tone || ""
                    icon: entry.modelData.icon || ""
                    progress: entry.modelData.progress ?? -2
                    name: entry.modelData.name
                    cover: entry.modelData.cover || ({})
                }
                Ringed {
                    anchors.fill: parent
                    visible: !entry.jacket
                    focused: entry.selected
                    fill: focused ? Theme.focusTint : Theme.glassRow
                    Icon {
                        x: 23 * browse.u
                        y: x
                        width: 55 * browse.u
                        height: width
                        path: Theme.icons[({all:"all",catalog:"all",add:"add",devmode:"code"})[entry.modelData.kind]] || ""
                        color: parent.labelColor
                    }
                    Label {
                        anchors {left: parent.left; right: parent.right; bottom: parent.bottom; margins: 23 * browse.u}
                        opacity: strip.detailOpacity
                        text: entry.modelData.name
                        color: parent.labelColor
                        wrapMode: Text.WordWrap
                        maximumLineCount: 3
                        elide: Text.ElideRight
                    }
                }
            }
        }
    }
    Cards {
        visible: !browse.home && !(browse.search && browse.info.editing)
        x: pane.contentInset
        y: browse.cardsY
        cards: browse.info.cards || []
        current: !browse.catalog || !browse.info.action
    }
    Label {
        visible: browse.catalog && text !== ""
        x: pane.contentInset
        y: 271 * browse.u
        width: pane.width - 2 * pane.padding
        text: browse.info.description || ""
        elide: Text.ElideRight
        font.pixelSize: 28 * browse.u
        color: Theme.muted
    }
    Column {
        id: catalogDetails
        visible: browse.catalog
        x: pane.contentInset
        y: ((browse.info.cards || []).length ? 637 : 344) * browse.u
        width: pane.width - 2 * pane.padding
        spacing: 12 * browse.u
        Label {
            objectName: "catalogStatus"
            visible: text !== ""
            width: parent.width
            text: browse.info.status || ""
            elide: Text.ElideRight
            font.pixelSize: 28 * browse.u
            color: browse.info.error ? Theme.coral : Theme.muted
        }
        Label {
            visible: text !== ""
            width: parent.width
            text: browse.info.gameDescription || ""
            elide: Text.ElideRight
            font.pixelSize: 30 * browse.u
        }
        Label {
            objectName: "catalogNote"
            visible: text !== ""
            width: parent.width
            text: browse.info.note || ""
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
            font.pixelSize: 26 * browse.u
            color: Theme.muted
        }
        Label {
            visible: (browse.info.cards || []).length > 0
            text: (browse.info.position || 0) + " of " + (browse.info.count || 0)
                  + "    " + (browse.info.adding ? "Adding game…" : (browse.info.confirmHint || ""))
                  + (browse.info.count > 6 ? "    " + browse.info.pageHint : "")
            color: Theme.muted
            font.pixelSize: 24 * browse.u
        }
        Row {
            spacing: 20 * browse.u
            Repeater {
                model: browse.catalog ? ["refresh", "unfollow"] : []
                delegate: Ringed {
                    required property string modelData
                    width: 288 * browse.u
                    height: 66 * browse.u
                    focused: browse.info.action === modelData && !root.modalOpen
                    fill: focused ? Theme.focusTint : Theme.glassRow
                    Label {
                        anchors.centerIn: parent
                        text: parent.modelData === "refresh" ? "Refresh catalog" : "Unfollow"
                        color: parent.labelColor
                        font.pixelSize: 28 * browse.u
                    }
                }
            }
        }
    }
    Label {
        visible: !browse.catalog && !browse.home && !(browse.search && browse.info.editing) && browse.info.count === 0
        x: pane.contentInset
        y: browse.cardsY + 28 * browse.u
        text: browse.search ? "No matching games" : "No games in this collection yet"
        color: Theme.muted
    }
    Item {
        id: viewport
        visible: browse.home
        x: pane.contentInset - 20 * browse.u
        y: pane.contentTop - 30 * browse.u
        width: browse.width - 2 * x
        height: pane.contentBottom + 22 * browse.u - y
        clip: true
        readonly property real edgeFadeHeight: 90 * browse.u
        // Cover the outermost raster sample even at fractional viewport coordinates.
        readonly property int edgeBleed: 2
        readonly property real pitch: 332 * browse.u
        readonly property real cardTop: 62 * browse.u
        Item {
            id: feed
            objectName: "homeShelfFeed"
            width: parent.width
            height: shelves.count > 0 ? (shelves.count - 1) * viewport.pitch + viewport.cardTop + browse.cardSide : 0
            readonly property int firstShelf: browse.info.first || 0
            y: {
                const atTop = pane.contentTop - viewport.y
                const atBottom = pane.contentBottom - viewport.y - height
                const rowOffset = viewport.edgeFadeHeight - firstShelf * viewport.pitch
                return Math.min(atTop, Math.max(atBottom, rowOffset))
            }
            Behavior on y {
                enabled: browse.home && root.live
                NumberAnimation { duration: 260; easing.type: Easing.InOutSine }
            }
            Repeater {
                id: shelves
                model: (browse.info.rows || []).length
                delegate: Item {
                    id: shelfRow
                    required property int index
                    readonly property var row: (browse.info.rows || [])[index] || ({})
                    x: 20 * browse.u
                    y: index * viewport.pitch
                    width: parent.width - 2 * x
                    height: viewport.pitch
                    visible: y + feed.y + height > 0 && y + feed.y < viewport.height
                    Label {
                        y: 2 * browse.u
                        text: shelfRow.row.title || ""
                        font.pixelSize: 34 * browse.u
                        font.weight: Theme.medium
                    }
                    Cards {
                        objectName: shelfRow.index === 0 ? "continuePlaying" : ""
                        y: viewport.cardTop
                        // Leave only artwork in the upper peek. Restore titles as
                        // the row moves back into view, including mid-scroll reversals.
                        readonly property real bottomInView: feed.y + shelfRow.y + y + browse.cardSide
                        detailOpacity: viewport.edgeFadeHeight > 0 ? Math.max(0, Math.min(1,
                            (bottomInView - viewport.edgeFadeHeight) / viewport.edgeFadeHeight)) : 1
                        current: shelfRow.index === browse.info.current
                        selectedIndex: shelfRow.row.index ?? 0
                        cards: shelfRow.row.cards || []
                    }
                    Label {
                        visible: (shelfRow.row.cards || []).length === 0
                        y: 100 * browse.u
                        text: "No games in this collection yet"
                        color: Theme.muted
                    }
                    // Nothing to play yet (navigation.py, EMPTY_HINT): what
                    // the Get started tiles are for.
                    Label {
                        objectName: "homeEmptyHint"
                        visible: shelfRow.index === 0 && (browse.info.hint || "") !== ""
                        y: viewport.cardTop + browse.cardSide + 40 * browse.u
                        width: Math.min(parent.width, 1100 * browse.u)
                        text: browse.info.hint || ""
                        wrapMode: Text.WordWrap
                        font.weight: Theme.medium
                        color: Theme.muted
                    }
                }
            }
        }
        RoomGlass {
            objectName: "homeTopFade"
            anchors.top: parent.top
            anchors.topMargin: -viewport.edgeBleed
            width: parent.width
            height: viewport.edgeFadeHeight + viewport.edgeBleed
            edgeFade: RoomGlass.FadeTop
            opacity: viewport.edgeFadeHeight > 0 ? Math.max(0, Math.min(1, -feed.y / viewport.edgeFadeHeight)) : 0
            visible: opacity > 0
        }
        RoomGlass {
            objectName: "homeBottomFade"
            anchors.bottom: parent.bottom
            anchors.bottomMargin: -viewport.edgeBleed
            width: parent.width
            height: viewport.edgeFadeHeight + viewport.edgeBleed
            edgeFade: RoomGlass.FadeBottom
            opacity: viewport.edgeFadeHeight > 0 ? Math.max(0, Math.min(1,
                (feed.y + feed.height - viewport.height) / viewport.edgeFadeHeight)) : 0
            visible: opacity > 0
        }
    }
    ModalBackdrop { visible: browse.optionsOpen }
    // Lift the actual game tile above the veil while its shelf slot stays in place.
    Item {
        id: menuTileSlot
        visible: browse.optionsOpen
        readonly property int col: (backend.options.index || 0) % 6
        x: pane.contentInset + col * (browse.cardSide + browse.cardGap)
        y: viewport.y + feed.y + viewport.cardTop
        width: browse.cardSide
        height: width
    }
    OptionsMenu {
        visible: browse.optionsOpen
        x: menuTileSlot.col < 4 ? menuTileSlot.x + 280 * browse.u : menuTileSlot.x - width - 36 * browse.u
        y: Math.min(menuTileSlot.y, browse.height - height - 120 * browse.u)
        items: backend.options.items || []
        current: backend.options.focus || 0
    }
    Item {
        id: keyboard
        readonly property real keyGap: 10 * browse.u
        readonly property real columnPitch: (width + keyGap) / 12
        visible: browse.search && browse.info.editing === true
        anchors.left: searchField.left
        anchors.right: searchField.right
        y: 329 * browse.u
        Repeater {
            model: parent.visible ? backend.nameLayout : []
            delegate: Ringed {
                required property var modelData
                x: modelData.col * keyboard.columnPitch
                y: modelData.row * 80 * browse.u
                width: modelData.span * keyboard.columnPitch - keyboard.keyGap
                height: 70 * browse.u
                focused: browse.info.keyRow === modelData.row && browse.info.keyCol === modelData.col
                fill: focused ? Theme.focusTint : Theme.glassRow
                Label {
                    anchors.centerIn: parent
                    text: parent.modelData.action === "done" ? "Search" : browse.info.shift ? parent.modelData.upper : parent.modelData.label
                    color: parent.labelColor
                }
            }
        }
    }
}
