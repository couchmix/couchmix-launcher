// Game asset credits (Settings > About; credits.py): the Toybox's packs on
// one wide pane of room glass, under its heading and a muted line. The
// list: each license on a raised row (its name, how many packs, a
// chevron: A opens it), its packs' credit lines under it, every line
// whole, wrapped by the backend so it knows how many fit; the focused row
// has the focus tint and grows, as Settings' rows do. A license: its text,
// a page of lines at a time, and how far it has scrolled at the right of
// the heading. With no credits to show, a line saying why.
import QtQuick

Fader {
    id: cr
    objectName: "creditsScreen"

    readonly property real u: root.u
    readonly property var info: backend.credits || ({})
    readonly property var rows: info.rows || []
    readonly property var lines: info.text || []
    readonly property bool reading: info.reading === true
    readonly property string message: info.message || ""
    readonly property real edge: surface.contentInset
    // credits.py's LINE_H, ROW_PAD, ROW_GAP and LIST_H, at 1080p.
    readonly property real lineH: 40 * u
    readonly property real rowPad: 24 * u

    WidePane {
        id: surface
        contentBottom: area.y + area.height
    }

    PaneHeading {
        id: heading
        pane: surface
        objectName: "creditsTitle"
        width: parent.width - 2 * surface.contentInset - more.implicitWidth - 40 * cr.u
        elide: Text.ElideRight
        text: cr.info.title || ""
    }

    Text {
        id: more
        objectName: "creditsMore"
        visible: text !== ""
        anchors.right: parent.right
        anchors.rightMargin: cr.edge
        anchors.baseline: heading.baseline
        textFormat: Text.PlainText
        text: cr.info.more || ""
        color: Theme.muted
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * cr.u
    }

    Text {
        objectName: "creditsLine"
        visible: text !== ""
        x: cr.edge
        y: 222 * cr.u
        width: cr.width - 2 * cr.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: cr.info.line || ""
        color: Theme.muted
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * cr.u
    }

    Item {
        id: area
        x: cr.edge
        y: 288 * cr.u
        width: cr.width - 2 * cr.edge
        height: 600 * cr.u

        Text {
            objectName: "creditsMessage"
            visible: cr.message !== ""
            anchors.centerIn: parent
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: cr.message
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * cr.u
        }

        Column {
            id: list
            objectName: "creditsList"
            visible: !cr.reading && cr.message === ""
            width: parent.width
            spacing: 4 * cr.u

            Repeater {
                model: cr.rows
                delegate: Ringed {
                    id: row
                    required property var modelData
                    readonly property bool head: modelData.kind === "license"
                    readonly property var words: modelData.lines || []
                    objectName: "creditsRow"
                    width: list.width
                    height: cr.rowPad + cr.lineH * Math.max(1, words.length)
                    z: focused ? 1 : 0  // the enlarged row over its neighbours
                    focused: !root.modalOpen && modelData.focused === true
                    fill: focused ? Theme.focusTint : head ? Theme.glassRow : "transparent"

                    Column {
                        x: (row.head ? 32 : 72) * cr.u
                        y: cr.rowPad / 2
                        width: row.width - x - (row.head ? detail.implicitWidth + 112 : 32) * cr.u
                        Repeater {
                            model: row.words
                            delegate: Text {
                                required property string modelData
                                objectName: "creditsRowLine"
                                width: parent.width
                                height: cr.lineH
                                verticalAlignment: Text.AlignVCenter
                                wrapMode: Text.Wrap
                                textFormat: Text.PlainText
                                text: modelData
                                color: row.labelColor
                                font.family: Theme.sans
                                font.weight: row.head ? Theme.semibold : Theme.medium
                                font.pixelSize: (row.head ? 30 : 28) * cr.u
                            }
                        }
                    }

                    // A license's row: how many packs, and A opens it.
                    Text {
                        id: detail
                        visible: row.head
                        anchors.right: chevron.left
                        anchors.rightMargin: 20 * cr.u
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: row.head ? row.modelData.detail || "" : ""
                        color: row.focused ? Theme.focusText : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 28 * cr.u
                    }
                    Icon {
                        id: chevron
                        objectName: "creditsChevron"
                        visible: row.head
                        anchors.right: parent.right
                        anchors.rightMargin: 32 * cr.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: 32 * cr.u
                        height: width
                        path: visible ? Theme.icons.chevron : ""
                        color: row.focused ? Theme.focusText : Theme.muted
                        stroke: 2
                    }
                }
            }
        }

        // A license's text, on a raised panel as Settings' rows are, its
        // lines 12 px in from its top and bottom edges.
        Rectangle {
            objectName: "creditsText"
            visible: cr.reading && cr.message === ""
            y: -12 * cr.u
            width: parent.width
            height: parent.height + 24 * cr.u
            radius: 20 * cr.u
            color: Theme.glassRow
            clip: true

            Column {
                x: 32 * cr.u
                y: 12 * cr.u
                width: parent.width - 64 * cr.u
                Repeater {
                    model: cr.reading ? cr.lines : []
                    delegate: Text {
                        required property string modelData
                        objectName: "creditsTextLine"
                        width: parent.width
                        height: cr.lineH
                        verticalAlignment: Text.AlignVCenter
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                        text: modelData
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 28 * cr.u
                    }
                }
            }
        }
    }
}
