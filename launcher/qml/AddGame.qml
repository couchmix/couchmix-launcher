import QtQuick

Fader {
    id: kbs

    readonly property real u: root.u
    readonly property real edge: surface.contentInset
    readonly property real gap: 12 * u
    readonly property real colW: (width - 2 * edge - 11 * gap) / 12
    readonly property real keyH: 66 * u
    readonly property var kb: backend.kb
    readonly property bool shift: kb.shift === true

    readonly property bool choosing: kb.sources !== undefined
    // A sign-in code (Google Antigravity's) has keys of its own.
    readonly property var layout: kb.layout === "code" ? backend.codeLayout : backend.kbLayout

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    WidePane {
        id: surface
        contentBottom: kbs.choosing ? sources.y + sources.height : keys.y + keys.height
    }

    PaneHeading {
        pane: surface
        text: kbs.choosing ? "Add a game" : (kbs.kb.heading || "Enter a game link")
    }
    Column {
        id: sources
        x: kbs.edge
        y: 238 * kbs.u
        width: kbs.width - 2 * kbs.edge
        spacing: 14 * kbs.u
        visible: kbs.choosing
        Repeater {
            model: kbs.kb.sources || []
            delegate: Ringed {
                id: sourceRow
                required property int index
                required property var modelData
                width: sources.width
                height: 112 * kbs.u
                focused: index === kbs.kb.sourceIndex
                fill: focused ? Theme.focusTint : Theme.glassRow
                Column {
                    x: 30 * kbs.u
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 5 * kbs.u
                    Text {
                        textFormat: Text.PlainText
                        text: modelData.label
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 33 * kbs.u
                        color: sourceRow.labelColor
                    }
                    Text {
                        textFormat: Text.PlainText
                        text: modelData.detail
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 25 * kbs.u
                        color: sourceRow.focused ? Theme.focusDetail : Theme.muted
                    }
                }
            }
        }
    }
    Text {
        x: kbs.edge
        y: 222 * kbs.u
        width: kbs.width - 2 * kbs.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        visible: !kbs.choosing
        text: kbs.kb.caption || "Enter a link to a .cmx cartridge."
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * kbs.u
    }

    Rectangle {
        id: field
        visible: !kbs.choosing
        readonly property bool selected: (kbs.kb.row ?? -1) === -1
        transform: FocusLift { item: field; selected: field.selected }
        objectName: "addField"
        x: kbs.edge
        y: 276 * kbs.u
        width: kbs.width - 2 * kbs.edge
        height: 96 * kbs.u
        radius: 18 * kbs.u
        color: selected ? Theme.focusTint : Theme.raised

        TextMetrics {
            id: before
            font: fieldText.font
            text: kbs.kb.before !== undefined ? kbs.kb.before : (kbs.kb.text || "").substring(0, kbs.kb.cursor || 0)
        }

        // The address scrolls so the caret stays in the field; scrolled, a
        // "…" at the left says the start is off that way, and the address
        // shows after it.
        Item {
            id: inside
            anchors.fill: parent
            anchors.leftMargin: 31 * kbs.u
            anchors.rightMargin: 31 * kbs.u
            readonly property real caretX: before.advanceWidth
            readonly property bool over: caretX > width - 8 * kbs.u

            Text {
                id: dots
                visible: inside.over
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: "…"
                color: field.selected ? Theme.focusDetail : Theme.muted
                font: fieldText.font
            }
            Item {
                id: clipper
                x: inside.over ? dots.implicitWidth + 4 * kbs.u : 0
                width: parent.width - x
                height: parent.height
                clip: true
                readonly property real shift: Math.max(0, inside.caretX - width + 8 * kbs.u)

                Text {
                    id: fieldText
                    x: -clipper.shift
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: kbs.kb.text || ""
                    color: field.selected ? Theme.focusText : Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 36 * kbs.u
                }
                Rectangle {
                    objectName: "caret"
                    x: inside.caretX - clipper.shift
                    anchors.verticalCenter: parent.verticalCenter
                    width: 3 * kbs.u
                    height: 48 * kbs.u
                    color: field.selected ? Theme.focusText : Theme.text
                }
            }
        }
    }

    // One line under the field: what went wrong (with the icon a tile's
    // badge has for it), or what's happening.
    Item {
        id: note
        objectName: "addNote"
        readonly property bool bad: kbs.kb.tone === "bad"
        x: kbs.edge
        y: 388 * kbs.u
        width: kbs.width - 2 * kbs.edge
        height: 34 * kbs.u
        visible: (kbs.kb.note || "") !== ""

        Icon {
            visible: note.bad
            anchors.verticalCenter: parent.verticalCenter
            width: 28 * kbs.u
            height: width
            path: note.bad ? Theme.icons.bad : ""
            color: Theme.coral
            stroke: 2.4
        }
        Text {
            x: note.bad ? 40 * kbs.u : 0
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - x
            textFormat: Text.PlainText
            text: kbs.kb.note || ""
            color: kbs.toneColor(kbs.kb.tone)
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * kbs.u
            elide: Text.ElideRight
        }
    }

    Item {
        id: keys
        visible: !kbs.choosing
        objectName: "keys"
        x: kbs.edge
        y: 446 * kbs.u
        width: kbs.width - 2 * kbs.edge
        height: 6 * kbs.keyH + 5 * kbs.gap

        Repeater {
            model: kbs.active && !kbs.choosing ? kbs.layout : []
            delegate: Rectangle {
                id: key
                required property var modelData
                readonly property bool selected: modelData.row === kbs.kb.row && modelData.col === kbs.kb.col
                transform: FocusLift { item: key; selected: key.selected }
                readonly property bool done: modelData.action === "done"
                readonly property bool lit: modelData.action === "shift" && kbs.shift
                readonly property bool word: modelData.label.length > 1
                objectName: "key"
                x: modelData.col * (kbs.colW + kbs.gap)
                y: modelData.row * (kbs.keyH + kbs.gap)
                width: modelData.span * kbs.colW + (modelData.span - 1) * kbs.gap
                height: kbs.keyH
                radius: 14 * kbs.u
                color: selected ? Theme.focusTint : done ? Theme.glassRow : lit ? Theme.text : Theme.raised
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 16 * kbs.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: kbs.shift ? parent.modelData.upper : parent.modelData.label
                    color: parent.selected ? Theme.focusText : parent.lit ? Theme.ground : Theme.text
                    font.family: Theme.sans
                    font.weight: parent.done ? Theme.bold : Theme.semibold
                    font.pixelSize: (parent.word ? 28 : 34) * kbs.u
                }
            }
        }
    }

}
