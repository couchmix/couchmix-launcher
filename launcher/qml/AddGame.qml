import QtQuick

Fader {
    id: kbs

    readonly property real u: root.u
    readonly property real edge: surface.contentInset
    readonly property var kb: backend.kb || ({})

    readonly property bool qrMode: kb.qrMode === true
    readonly property bool activeServer: kb.active === true
    readonly property bool starting: kb.starting === true
    readonly property var links: kb.links || []
    readonly property int maxVisibleLinks: 4
    readonly property var visibleLinks: links.length > maxVisibleLinks
                                        ? links.slice(links.length - maxVisibleLinks) : links
    readonly property int hiddenLinksCount: Math.max(0, links.length - maxVisibleLinks)

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    WidePane {
        id: surface
        contentBottom: kbs.qrMode
                       ? Math.max(qr.y + qr.height, qrDetails.y + qrDetails.height)
                       : keys.y + keys.height
    }

    PaneHeading {
        pane: surface
        objectName: "addHeading"
        text: kbs.qrMode ? "Add a game or catalog" : kbs.kb.catalog ? "Follow a catalog" : "Enter a game link"
    }

    // ─── QR link-entry mode (default) ─────────────────────────────────────

    Text {
        visible: kbs.qrMode
        x: kbs.edge
        y: 222 * kbs.u
        width: kbs.width - 2 * kbs.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: "Scan on your phone (same Wi-Fi) to paste a link or upload a .cmx file."
        color: Theme.muted
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * kbs.u
    }

    QrCode {
        id: qr
        objectName: "linkDropQr"
        visible: kbs.qrMode && (kbs.kb.qr && kbs.kb.qr.size > 0)
        x: kbs.edge
        y: 288 * kbs.u
        width: 420 * kbs.u
        height: 420 * kbs.u
        qrData: kbs.kb.qr || ({})
    }

    Rectangle {
        visible: kbs.qrMode && !qr.visible
        x: qr.x
        y: qr.y
        width: qr.width
        height: qr.height
        radius: 18 * kbs.u
        color: Theme.raised
        Text {
            anchors.centerIn: parent
            width: parent.width - 48 * kbs.u
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: kbs.starting ? "Starting local link page..."
                  : (kbs.kb.error || "") !== "" ? kbs.kb.error
                  : "QR session paused.\nRestart or type link on TV."
            color: (kbs.kb.error || "") !== "" ? Theme.coral : Theme.muted
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * kbs.u
        }
    }

    Column {
        id: qrDetails
        objectName: "linkDropDetails"
        visible: kbs.qrMode
        x: kbs.edge + 480 * kbs.u
        y: 288 * kbs.u
        width: kbs.width - x - kbs.edge
        spacing: 16 * kbs.u

        Text {
            objectName: "linkDropState"
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: kbs.starting ? "Starting link input..."
                  : (kbs.kb.error || "") !== "" ? kbs.kb.error
                  : kbs.activeServer
                    ? "Scan the QR code or open this address in any browser on your Wi-Fi."
                    : "QR session paused after inactivity."
            color: (kbs.kb.error || "") !== "" ? Theme.coral : Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 30 * kbs.u
        }

        Text {
            visible: (kbs.kb.url || "") !== ""
            objectName: "linkDropUrl"
            width: parent.width
            maximumLineCount: 2
            wrapMode: Text.WrapAnywhere
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: kbs.kb.url || ""
            color: Theme.accent
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 28 * kbs.u
        }

        Column {
            visible: kbs.links.length > 0
            objectName: "linkDropList"
            width: parent.width
            spacing: 8 * kbs.u

            Text {
                textFormat: Text.PlainText
                text: "Sent this session:"
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 22 * kbs.u
            }

            Repeater {
                model: kbs.visibleLinks
                delegate: Rectangle {
                    required property var modelData
                    objectName: "linkDropRow"
                    width: parent.width
                    height: 46 * kbs.u
                    radius: 12 * kbs.u
                    color: Theme.raised

                    Text {
                        anchors.left: parent.left
                        anchors.leftMargin: 18 * kbs.u
                        anchors.right: linkMeta.left
                        anchors.rightMargin: 14 * kbs.u
                        anchors.verticalCenter: parent.verticalCenter
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: modelData.title || modelData.url || ""
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 24 * kbs.u
                    }

                    Row {
                        id: linkMeta
                        anchors.right: parent.right
                        anchors.rightMargin: 18 * kbs.u
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 10 * kbs.u

                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(implicitWidth, 420 * kbs.u)
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: modelData.status || ""
                            color: modelData.tone === "bad" ? Theme.coral : Theme.text
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 22 * kbs.u
                        }
                    }
                }
            }

            Text {
                objectName: "linkDropMoreLinks"
                visible: kbs.hiddenLinksCount > 0
                textFormat: Text.PlainText
                text: "+" + kbs.hiddenLinksCount + " more"
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 21 * kbs.u
            }
        }

        Column {
            id: qrButtons
            width: parent.width
            spacing: 12 * kbs.u
            Repeater {
                model: kbs.kb.buttons || []
                delegate: Ringed {
                    id: btnRow
                    required property int index
                    required property var modelData
                    objectName: "linkDropBtn_" + modelData.id
                    width: qrButtons.width
                    height: 82 * kbs.u
                    focused: index === (kbs.kb.buttonIndex ?? 0)
                    fill: focused ? Theme.focusTint : Theme.glassRow
                    Text {
                        x: 28 * kbs.u
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: modelData.label
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * kbs.u
                        color: btnRow.labelColor
                    }
                }
            }
        }
    }

    // ─── On-screen keyboard fallback mode ─────────────────────────────────

    Text {
        x: kbs.edge
        y: 222 * kbs.u
        width: kbs.width - 2 * kbs.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        visible: !kbs.qrMode && !note.visible
        text: kbs.kb.catalog ? "Enter a catalog URL or a GitHub owner/repo." : "Enter a link to a .cmx.json or .cmx cartridge."
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * kbs.u
    }

    // Replaces the subtitle line above the field when an error or status is shown.
    Item {
        id: note
        objectName: "addNote"
        readonly property bool bad: kbs.kb.tone === "bad"
        x: kbs.edge
        y: 222 * kbs.u
        width: kbs.width - 2 * kbs.edge
        height: 34 * kbs.u
        visible: !kbs.qrMode && (kbs.kb.note || "") !== ""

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

    Rectangle {
        id: field
        visible: !kbs.qrMode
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
            text: kbs.kb.before || ""
        }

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

    OnScreenKeyboard {
        id: keys
        visible: !kbs.qrMode
        objectName: "keys"
        x: kbs.edge
        y: 400 * kbs.u
        width: kbs.width - 2 * kbs.edge
        rows: 6
        doneLabel: kbs.kb.catalog ? "Follow" : ""
        model: kbs.active && !kbs.qrMode ? backend.kbLayout : []
        focusRow: kbs.kb.row ?? -1
        focusCol: kbs.kb.col ?? 0
        shiftMode: kbs.kb.shiftMode || "off"
        hints: kbs.kb.hints || []
    }
}
