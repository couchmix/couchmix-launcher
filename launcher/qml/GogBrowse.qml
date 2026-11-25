// Curated GOG.com native recipes: "From GOG.com — Ready to play" grid + LAN companion QR linking.
import QtQuick

Fader {
    id: gog
    readonly property real u: root.u
    readonly property var info: backend.gog || ({})
    readonly property var auth: info.auth || ({})
    readonly property string authState: auth.state || "idle"
    readonly property bool authActive: authState === "starting" || authState === "pending" || authState === "error"
    readonly property bool codeOsk: info.code_osk === true
    readonly property var kb: info.kb || ({})
    readonly property bool shift: kb.shift === true
    readonly property var games: info.games || []
    readonly property int sel: info.focus || 0
    readonly property int firstRow: info.row || 0
    readonly property int cols: info.cols || 5
    readonly property var focusedGame: (games.length > 0 && sel >= 0 && sel < games.length) ? games[sel] : null
    readonly property real edge: surface.contentInset
    readonly property real gap: 40 * u
    readonly property real kbGap: 12 * u
    readonly property real colW: (width - 2 * edge - 11 * kbGap) / 12
    readonly property real keyH: 66 * u
    readonly property real gridTop: status.y + (status.height > 0 ? status.height + 20 * u : 0)
    readonly property real tile: Math.min((width - 2 * edge - (cols - 1) * gap) / cols,
                                          (height - 120 * u - surface.padding - gridTop - gap) / 2)
    readonly property real columnPitch: cols > 1 ? (width - 2 * edge - tile) / (cols - 1) : 0
    readonly property real pitch: tile + gap

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    WidePane {
        id: surface
        contentBottom: gog.codeOsk ? codeKeys.y + codeKeys.height
                       : authPane.visible ? authPane.y + authPane.height
                       : gridView.visible ? gog.gridTop + gridView.restingHeight
                       : status.y + status.height
    }

    PaneHeading {
        pane: surface
        objectName: "gogHeading"
        text: gog.codeOsk ? "Enter GOG.com code" : "From GOG.com — Ready to play"
    }

    Row {
        visible: !gog.codeOsk
        x: gog.edge
        y: 224 * gog.u
        spacing: 16 * gog.u

        Rectangle {
            objectName: "gogAccountPill"
            height: 44 * gog.u
            width: acctLabel.implicitWidth + 32 * gog.u
            radius: 22 * gog.u
            color: gog.info.linked === true ? Theme.focusTint : Theme.raised
            Text {
                id: acctLabel
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: gog.info.linked === true
                      ? ("Connected" + ((gog.info.username || "") !== "" ? (" · " + gog.info.username) : ""))
                      : "Not connected — Press Y to link GOG.com"
                color: gog.info.linked === true ? Theme.focusText : Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 24 * gog.u
            }
        }
    }

    // Inline LAN companion QR auth panel when connecting GOG.com
    Item {
        id: authPane
        objectName: "gogAuthPane"
        visible: gog.authActive && !gog.codeOsk
        x: gog.edge
        y: 296 * gog.u
        width: gog.width - 2 * gog.edge
        height: 440 * gog.u

        QrCode {
            id: gogQr
            objectName: "gogAuthQr"
            x: 0
            y: 0
            width: 400 * gog.u
            height: 400 * gog.u
            qrData: gog.auth.qr || ({})
        }

        Rectangle {
            visible: !gogQr.visible
            x: gogQr.x
            y: gogQr.y
            width: gogQr.width
            height: gogQr.height
            radius: 18 * gog.u
            color: Theme.raised
            Text {
                anchors.centerIn: parent
                width: parent.width - 40 * gog.u
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: gog.authState === "starting" ? "Starting GOG.com sign-in..."
                      : (gog.auth.detail || "Sign-in unavailable.")
                color: gog.authState === "error" ? Theme.coral : Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * gog.u
            }
        }

        Column {
            x: 450 * gog.u
            y: 24 * gog.u
            width: authPane.width - x
            spacing: 18 * gog.u

            Text {
                width: parent.width
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: gog.authState === "pending"
                      ? "Scan the QR code with your phone to sign in to GOG.com and send the authorization code to your console."
                      : gog.authState === "error"
                        ? (gog.auth.detail || "GOG.com sign-in failed. Press A to try again.")
                        : "Contacting GOG.com..."
                color: gog.authState === "error" ? Theme.coral : Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 30 * gog.u
            }

            Text {
                visible: (gog.auth.user_code || "") !== ""
                textFormat: Text.PlainText
                text: "Code: " + (gog.auth.user_code || "")
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 40 * gog.u
            }

            Text {
                visible: (gog.auth.url || "") !== ""
                width: parent.width
                wrapMode: Text.WrapAnywhere
                maximumLineCount: 2
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: gog.auth.url || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 24 * gog.u
            }

            Text {
                visible: gog.authState === "pending"
                width: parent.width
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: "Already have a redirect code? Press Y to enter it on this console."
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 23 * gog.u
            }
        }
    }

    // On-console fallback OSK for entering a GOG authorization code / redirect URL
    Text {
        visible: gog.codeOsk
        x: gog.edge
        y: 222 * gog.u
        width: gog.width - 2 * gog.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: "Type or paste the GOG.com redirect URL or authorization code."
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * gog.u
    }

    Rectangle {
        id: codeField
        visible: gog.codeOsk
        objectName: "gogCodeField"
        readonly property bool selected: gog.codeOsk && gog.kb.row !== undefined && gog.kb.row < 0
        transform: FocusLift { item: codeField; selected: codeField.selected }
        x: gog.edge
        y: 276 * gog.u
        width: gog.width - 2 * gog.edge
        height: 96 * gog.u
        radius: 18 * gog.u
        color: selected ? Theme.focusTint : Theme.raised

        TextMetrics {
            id: codeBefore
            font: codeFieldText.font
            text: gog.kb.before !== undefined ? gog.kb.before : (gog.kb.text || "").substring(0, gog.kb.cursor || 0)
        }

        Item {
            id: codeInside
            anchors.fill: parent
            anchors.leftMargin: 31 * gog.u
            anchors.rightMargin: 31 * gog.u
            clip: true
            readonly property real shiftX: Math.max(0, codeBefore.advanceWidth - width + 8 * gog.u)

            Text {
                id: codeFieldText
                x: -codeInside.shiftX
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: gog.kb.text || ""
                color: codeField.selected ? Theme.focusText : Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 34 * gog.u
            }
            Rectangle {
                x: codeBefore.advanceWidth - codeInside.shiftX
                anchors.verticalCenter: parent.verticalCenter
                width: 3 * gog.u
                height: 46 * gog.u
                color: codeField.selected ? Theme.focusText : Theme.text
            }
        }
    }

    Item {
        id: codeNote
        objectName: "gogCodeNote"
        readonly property bool bad: gog.kb.tone === "bad"
        x: gog.edge
        y: 388 * gog.u
        width: gog.width - 2 * gog.edge
        height: 34 * gog.u
        visible: gog.codeOsk && (gog.kb.note || "") !== ""

        Text {
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width
            textFormat: Text.PlainText
            text: gog.kb.note || ""
            color: gog.toneColor(gog.kb.tone)
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 26 * gog.u
            elide: Text.ElideRight
        }
    }

    Item {
        id: codeKeys
        objectName: "gogCodeKeys"
        visible: gog.codeOsk
        x: gog.edge
        y: 446 * gog.u
        width: gog.width - 2 * gog.edge
        height: 6 * gog.keyH + 5 * gog.kbGap

        Repeater {
            model: backend.kbLayout
            delegate: Rectangle {
                id: key
                required property var modelData
                readonly property bool selected: modelData.row === gog.kb.row && modelData.col === gog.kb.col
                transform: FocusLift { item: key; selected: key.selected }
                readonly property bool done: modelData.action === "done"
                readonly property bool lit: modelData.action === "shift" && gog.shift
                readonly property bool word: modelData.label.length > 1
                x: modelData.col * (gog.colW + gog.kbGap)
                y: modelData.row * (gog.keyH + gog.kbGap)
                width: modelData.span * gog.colW + (modelData.span - 1) * gog.kbGap
                height: gog.keyH
                radius: 14 * gog.u
                color: selected ? Theme.focusTint : done ? Theme.accent : lit ? Theme.text : Theme.raised
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 16 * gog.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: parent.done ? "Connect" : (gog.shift ? parent.modelData.upper : parent.modelData.label)
                    color: parent.selected ? Theme.focusText : parent.done ? Theme.onAccent : parent.lit ? Theme.ground : Theme.text
                    font.family: Theme.sans
                    font.weight: parent.done ? Theme.bold : Theme.semibold
                    font.pixelSize: (parent.word ? 28 : 34) * gog.u
                }
            }
        }
    }

    Column {
        id: status
        objectName: "gogStatus"
        visible: !gog.authActive && !gog.codeOsk
        x: gog.edge
        y: 292 * gog.u
        width: gog.width - 2 * x
        spacing: 14 * gog.u

        Row {
            visible: !gog.info.loading && gog.focusedGame !== null
            spacing: 16 * gog.u
            Text {
                width: Math.min(implicitWidth, status.width - 360 * gog.u)
                textFormat: Text.PlainText
                text: gog.focusedGame
                      ? (gog.focusedGame.name
                         + (gog.focusedGame.creator ? (" · " + gog.focusedGame.creator) : ""))
                      : ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 26 * gog.u
                elide: Text.ElideRight
            }
            Rectangle {
                visible: gog.focusedGame !== null && (gog.focusedGame.recipe_label || "") !== ""
                height: 36 * gog.u
                width: recipeText.implicitWidth + 24 * gog.u
                radius: 18 * gog.u
                color: Theme.raised
                Text {
                    id: recipeText
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: gog.focusedGame ? (gog.focusedGame.recipe_label || "") : ""
                    color: gog.focusedGame && gog.focusedGame.recipe_kind === "portmaster_bridge"
                           ? Theme.accent : Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 22 * gog.u
                }
            }
        }

        Text {
            visible: gog.info.loading === true
            anchors.horizontalCenter: parent.horizontalCenter
            textFormat: Text.PlainText
            text: "Loading GOG.com curated recipes..."
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 34 * gog.u
        }

        Text {
            visible: !gog.info.loading && (gog.info.error || "") !== ""
            anchors.horizontalCenter: parent.horizontalCenter
            width: gog.width - 2 * gog.edge
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: gog.info.error || ""
            color: Theme.coral
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * gog.u
        }

        Column {
            visible: !gog.info.loading && (gog.info.error || "") === ""
                     && gog.games.length === 0 && gog.info.linked !== true
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 18 * gog.u
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                textFormat: Text.PlainText
                text: "Connect your GOG.com account to install native ScummVM, DOS, and PortMaster classics."
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * gog.u
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                textFormat: Text.PlainText
                text: "Press A to connect GOG.com with a QR code."
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 30 * gog.u
            }
        }

        Text {
            visible: !gog.info.loading && (gog.info.error || "") === ""
                     && gog.games.length === 0 && gog.info.linked === true
            anchors.horizontalCenter: parent.horizontalCenter
            textFormat: Text.PlainText
            text: "No supported GOG.com native recipes found in your library yet."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * gog.u
        }
    }

    Item {
        id: gridView
        objectName: "gogGrid"
        visible: !gog.authActive && !gog.codeOsk && !gog.info.loading && gog.games.length > 0
        x: 0
        y: gog.gridTop - 20 * gog.u
        width: gog.width
        readonly property int rows: Math.min(2, Math.ceil(gog.games.length / gog.cols) - gog.firstRow)
        readonly property real restingHeight: Math.max(0, rows * gog.pitch - gog.gap)
        height: restingHeight + 40 * gog.u
        clip: true

        Item {
            y: 20 * gog.u - gog.firstRow * gog.pitch
            width: parent.width

            Repeater {
                model: gog.games
                delegate: Tile {
                    required property int index
                    required property var modelData
                    readonly property int r: Math.floor(index / gog.cols)
                    readonly property int c: index % gog.cols
                    readonly property bool focused: index === gog.sel

                    objectName: "gogTile"
                    kind: "game"
                    name: modelData.name || ""
                    badge: modelData.badge || ""
                    brief: modelData.badge || ""
                    tone: modelData.tone || "muted"
                    cover: modelData.cover || ({})
                    compact: true
                    target: focused ? gog.tile + 18 * gog.u : gog.tile
                    side: gog.tile + 18 * gog.u
                    x: gog.edge + c * gog.columnPitch - (size - gog.tile) / 2
                    y: r * gog.pitch - (size - gog.tile) / 2
                    ring: focused && !root.modalOpen
                    visible: r >= gog.firstRow && r <= gog.firstRow + 2
                }
            }
        }
    }
}
