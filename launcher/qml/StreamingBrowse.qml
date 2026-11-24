// Streaming Hub: 3 TV-readable tabs (PlayStation Remote Play, Xbox Cloud, GeForce NOW).
import QtQuick

Fader {
    id: stream
    readonly property real u: root.u
    readonly property var info: backend.streaming || ({})
    readonly property var tabs: info.tabs || [
        { id: "playstation", label: "PlayStation" },
        { id: "xcloud", label: "Xbox Cloud" },
        { id: "gfn", label: "GeForce NOW" }
    ]
    readonly property string tab: info.tab || "playstation"
    readonly property bool tabsFocused: info.tabs_focused === true
    readonly property var psRows: info.ps_rows || []
    readonly property var games: info.games || []
    readonly property var auth: info.auth || ({})
    readonly property string authState: auth.state || "idle"
    readonly property bool authActive: tab !== "playstation" && (authState === "starting" || authState === "pending" || authState === "error")
    readonly property int sel: info.focus || 0
    readonly property int firstRow: info.row || 0
    readonly property int cols: info.cols || 5
    readonly property real edge: surface.contentInset
    readonly property real gap: 40 * u
    readonly property real gridTop: cloudStatus.y + (cloudStatus.height > 0 ? cloudStatus.height + 20 * u : 0)
    readonly property real tile: Math.min((width - 2 * edge - (cols - 1) * gap) / cols,
                                          (height - 120 * u - surface.padding - gridTop - gap) / 2)
    readonly property real columnPitch: cols > 1 ? (width - 2 * edge - tile) / (cols - 1) : 0
    readonly property real pitch: tile + gap

    WidePane {
        id: surface
        contentBottom: stream.tab === "playstation"
                       ? psColumn.y + psColumn.height
                       : stream.authActive
                         ? cloudAuthPane.y + cloudAuthPane.height
                         : cloudGrid.visible
                           ? stream.gridTop + cloudGrid.restingHeight
                           : cloudStatus.y + cloudStatus.height
    }

    PaneHeading {
        pane: surface
        text: "Streaming"
    }

    Row {
        objectName: "streamingTabs"
        x: stream.edge
        y: 224 * stream.u
        spacing: 24 * stream.u

        Repeater {
            model: stream.tabs
            delegate: Rectangle {
                id: tabPill
                required property var modelData
                readonly property bool current: stream.tab === modelData.id
                readonly property bool focused: current && stream.tabsFocused && !root.modalOpen
                transform: FocusLift { item: tabPill; selected: tabPill.focused }
                height: 56 * stream.u
                width: tabLabel.implicitWidth + 44 * stream.u
                radius: 28 * stream.u
                color: current ? Theme.focusTint : Theme.raised
                border.width: focused ? 3 * stream.u : 0
                border.color: Theme.ring
                Text {
                    id: tabLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: modelData.label
                    color: current ? Theme.focusText : Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * stream.u
                }
            }
        }
    }

    // ── PlayStation Remote Play Tab ──
    Column {
        id: psColumn
        objectName: "psStreamingTab"
        visible: stream.tab === "playstation"
        x: stream.edge
        y: 308 * stream.u
        width: stream.width - 2 * stream.edge
        spacing: 16 * stream.u

        Text {
            visible: stream.info.ps_discovering === true
            textFormat: Text.PlainText
            text: "Scanning local network for PlayStation 4 / PlayStation 5 consoles..."
            color: Theme.sky
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 26 * stream.u
        }

        Repeater {
            model: stream.psRows
            delegate: Ringed {
                id: psRow
                required property var modelData
                readonly property string kind: modelData.kind || ""
                focused: modelData.focused === true && !root.modalOpen
                fill: focused ? Theme.focusTint : Theme.raised
                width: psColumn.width
                height: 86 * stream.u

                Text {
                    x: 28 * stream.u
                    anchors.verticalCenter: parent.verticalCenter
                    width: psRow.kind === "console" ? parent.width * 0.48 : parent.width - 240 * stream.u
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: psRow.kind === "console"
                          ? ((psRow.modelData.host_name || "PlayStation")
                             + "  ·  " + (psRow.modelData.host_type || "ps5").toUpperCase()
                             + "  (" + (psRow.modelData.host_ip || "") + ")")
                          : psRow.kind === "discovered"
                            ? ("Found on LAN: " + (psRow.modelData.host_name || "PlayStation")
                               + " (" + (psRow.modelData.host_ip || "") + ")")
                            : (psRow.modelData.label || "")
                    color: psRow.labelColor
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * stream.u
                }

                // Inline action pills for paired consoles (Pin to Home / Wake / Unpair)
                Row {
                    visible: psRow.kind === "console"
                    anchors.right: parent.right
                    anchors.rightMargin: 24 * stream.u
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 12 * stream.u

                    Repeater {
                        model: psRow.modelData.actions || []
                        delegate: Rectangle {
                            required property int index
                            required property string modelData
                            readonly property bool activeAct: psRow.focused && index === (psRow.modelData.action_focus || 0)
                            height: 48 * stream.u
                            width: actLabel.implicitWidth + 32 * stream.u
                            radius: 24 * stream.u
                            color: activeAct ? Theme.accent : Theme.ground
                            Text {
                                id: actLabel
                                anchors.centerIn: parent
                                textFormat: Text.PlainText
                                text: modelData
                                color: activeAct ? Theme.onAccent : Theme.text
                                font.family: Theme.sans
                                font.weight: Theme.bold
                                font.pixelSize: 22 * stream.u
                            }
                        }
                    }
                }

                Text {
                    visible: psRow.kind !== "console"
                    anchors.right: parent.right
                    anchors.rightMargin: 28 * stream.u
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: psRow.kind === "discovered" ? "Pair  ›" : "›"
                    color: psRow.labelColor
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * stream.u
                }
            }
        }
    }

    // ── Cloud Auth QR Panel (xCloud / GeForce NOW) ──
    Item {
        id: cloudAuthPane
        objectName: "cloudAuthPane"
        visible: stream.authActive
        x: stream.edge
        y: 308 * stream.u
        width: stream.width - 2 * stream.edge
        height: 440 * stream.u

        QrCode {
            id: cloudQr
            objectName: "cloudAuthQr"
            x: 0
            y: 0
            width: 400 * stream.u
            height: 400 * stream.u
            qrData: stream.auth.qr || ({})
        }

        Rectangle {
            visible: !cloudQr.visible
            x: cloudQr.x
            y: cloudQr.y
            width: cloudQr.width
            height: cloudQr.height
            radius: 18 * stream.u
            color: Theme.raised
            Text {
                anchors.centerIn: parent
                width: parent.width - 40 * stream.u
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: stream.authState === "starting" ? "Starting cloud sign-in..."
                      : (stream.auth.detail || "Sign-in unavailable.")
                color: stream.authState === "error" ? Theme.coral : Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * stream.u
            }
        }

        Column {
            x: 450 * stream.u
            y: 24 * stream.u
            width: cloudAuthPane.width - x
            spacing: 20 * stream.u

            Text {
                width: parent.width
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: stream.authState === "pending"
                      ? ("Scan with your phone to link " + (stream.info.provider_name || "Cloud Gaming") + ".")
                      : stream.authState === "error"
                        ? (stream.auth.detail || "Sign-in failed. Press A to try again.")
                        : "Contacting cloud service..."
                color: stream.authState === "error" ? Theme.coral : Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * stream.u
            }

            Text {
                visible: (stream.auth.user_code || "") !== ""
                textFormat: Text.PlainText
                text: "Code: " + (stream.auth.user_code || "")
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 42 * stream.u
            }

            Text {
                visible: (stream.auth.url || "") !== ""
                width: parent.width
                wrapMode: Text.WrapAnywhere
                maximumLineCount: 2
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: stream.auth.url || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 24 * stream.u
            }
        }
    }

    // ── Cloud Gaming Status & Grid (xCloud / GeForce NOW) ──
    Column {
        id: cloudStatus
        visible: stream.tab !== "playstation" && !stream.authActive
        x: stream.edge
        y: 300 * stream.u
        width: stream.width - 2 * x
        spacing: 14 * stream.u

        Row {
            spacing: 16 * stream.u
            Rectangle {
                height: 38 * stream.u
                width: cloudAcctLabel.implicitWidth + 28 * stream.u
                radius: 19 * stream.u
                color: stream.info.linked === true ? Theme.focusTint : Theme.raised
                Text {
                    id: cloudAcctLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: stream.info.linked === true
                          ? ("Linked" + ((stream.info.username || "") !== "" ? (" · " + stream.info.username) : ""))
                          : "Not linked — Press Y to connect via QR"
                    color: stream.info.linked === true ? Theme.focusText : Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 22 * stream.u
                }
            }
        }

        Text {
            visible: stream.info.loading === true
            anchors.horizontalCenter: parent.horizontalCenter
            textFormat: Text.PlainText
            text: "Loading " + (stream.info.provider_name || "cloud") + " catalog..."
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 34 * stream.u
        }

        Text {
            visible: !stream.info.loading && (stream.info.error || "") !== ""
            anchors.horizontalCenter: parent.horizontalCenter
            width: stream.width - 2 * stream.edge
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: stream.info.error || ""
            color: Theme.coral
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * stream.u
        }

        Text {
            visible: !stream.info.loading && (stream.info.error || "") === ""
                     && stream.games.length === 0
            anchors.horizontalCenter: parent.horizontalCenter
            textFormat: Text.PlainText
            text: stream.info.linked === true
                  ? "No gamepad-verified cloud games available right now."
                  : ("Press A to connect " + (stream.info.provider_name || "your account") + " via QR.")
            color: stream.info.linked === true ? Theme.muted : Theme.accent
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * stream.u
        }
    }

    Item {
        id: cloudGrid
        visible: stream.tab !== "playstation" && !stream.authActive && !stream.info.loading && stream.games.length > 0
        x: 0
        y: stream.gridTop - 20 * stream.u
        width: stream.width
        readonly property int rows: Math.min(2, Math.ceil(stream.games.length / stream.cols) - stream.firstRow)
        readonly property real restingHeight: Math.max(0, rows * stream.pitch - stream.gap)
        height: restingHeight + 40 * stream.u
        clip: true

        Item {
            y: 20 * stream.u - stream.firstRow * stream.pitch
            width: parent.width

            Repeater {
                model: stream.games
                delegate: Tile {
                    required property int index
                    required property var modelData
                    readonly property int r: Math.floor(index / stream.cols)
                    readonly property int c: index % stream.cols
                    readonly property bool focused: !stream.tabsFocused && index === stream.sel

                    objectName: "cloudTile"
                    kind: "game"
                    name: modelData.name || ""
                    badge: modelData.badge || ""
                    brief: modelData.badge || ""
                    tone: modelData.tone || "sky"
                    cover: modelData.cover || ({})
                    compact: true
                    target: focused ? stream.tile + 18 * stream.u : stream.tile
                    side: stream.tile + 18 * stream.u
                    x: stream.edge + c * stream.columnPitch - (size - stream.tile) / 2
                    y: r * stream.pitch - (size - stream.tile) / 2
                    ring: focused && !root.modalOpen
                    visible: r >= stream.firstRow && r <= stream.firstRow + 2
                }
            }
        }
    }
}
