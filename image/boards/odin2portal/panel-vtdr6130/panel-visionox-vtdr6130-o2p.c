// SPDX-License-Identifier: GPL-2.0-only
/*
 * Visionox VTDR6130 COG AMOLED panel driver for the AYN Odin 2 Portal.
 *
 * Based on Teguh Sobirin's panel-visionox-vtdr6130-cog driver and
 * TheWeaklessOne's AYN Odin 2 Portal VTDR6130 patches (ROCKNIX PR #3664),
 * derived from AYN's Android node qcom,mdss_dsi_vtdr6130_dsc_cmd.
 */

#include <linux/backlight.h>
#include <linux/delay.h>
#include <linux/gpio/consumer.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/regulator/consumer.h>

#include <video/mipi_display.h>

#include <drm/display/drm_dsc.h>
#include <drm/display/drm_dsc_helper.h>
#include <drm/drm_connector.h>
#include <drm/drm_crtc.h>
#include <drm/drm_edid.h>
#include <drm/drm_mipi_dsi.h>
#include <drm/drm_modes.h>
#include <drm/drm_panel.h>

#define VTDR6130_BL_MIN		100
#define VTDR6130_BL_MAX		3413
#define VTDR6130_BL_DEFAULT	2400

struct vtdr6130_o2p {
	struct drm_panel panel;
	struct drm_connector *connector;
	struct mipi_dsi_device *dsi;
	enum drm_panel_orientation orientation;
	struct gpio_desc *reset_gpio;
	struct regulator_bulk_data *supplies;
	bool prepared;
};

static const struct regulator_bulk_data panel_supplies[] = {
	{ .supply = "vdd" },
	{ .supply = "vddio" },
	{ .supply = "vci" },
	{ .supply = "vdd18" },
	{ .supply = "vdd28" },
};

/* Android timings for qcom,mdss_dsi_vtdr6130_dsc_cmd:
 * h: 44/10/100, v: 18 (120 Hz) or 1974 (60 Hz) / 4 / 14.
 */
static const struct drm_display_mode vtdr6130_portal_modes[] = {
	{
		/* 120Hz */
		.clock = (1080 + 44 + 10 + 100) * (1920 + 18 + 4 + 14) * 120 / 1000,
		.hdisplay = 1080,
		.hsync_start = 1080 + 44,
		.hsync_end = 1080 + 44 + 10,
		.htotal = 1080 + 44 + 10 + 100,
		.vdisplay = 1920,
		.vsync_start = 1920 + 18,
		.vsync_end = 1920 + 18 + 4,
		.vtotal = 1920 + 18 + 4 + 14,
	},
	{
		/* 60Hz */
		.clock = (1080 + 44 + 10 + 100) * (1920 + 1974 + 4 + 14) * 60 / 1000,
		.hdisplay = 1080,
		.hsync_start = 1080 + 44,
		.hsync_end = 1080 + 44 + 10,
		.htotal = 1080 + 44 + 10 + 100,
		.vdisplay = 1920,
		.vsync_start = 1920 + 1974,
		.vsync_end = 1920 + 1974 + 4,
		.vtotal = 1920 + 1974 + 4 + 14,
	},
};

/* EDID 1.4: PNP "AYN", product 0x6130, "Odin2 Portal" / "VTDR6130",
 * DCI-P3 / D65, gamma 2.2, 87x155 mm.
 */
static const u8 vtdr6130_portal_edid[] = {
	0x00, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x00, 0x07, 0x2e, 0x30, 0x61,
	0x00, 0x00, 0x00, 0x00, 0x00, 0x22, 0x01, 0x04, 0xb0, 0x09, 0x10, 0x78,
	0x02, 0x0f, 0x91, 0xae, 0x52, 0x43, 0xb0, 0x26, 0x0f, 0x50, 0x54, 0x00,
	0x00, 0x00, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01,
	0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x24, 0x71, 0x38, 0x9a, 0x40, 0x80,
	0x24, 0x70, 0x2c, 0x0a, 0x24, 0x04, 0x57, 0x9b, 0x00, 0x00, 0x00, 0x18,
	0x00, 0x00, 0x00, 0xfc, 0x00, 0x4f, 0x64, 0x69, 0x6e, 0x32, 0x20, 0x50,
	0x6f, 0x72, 0x74, 0x61, 0x6c, 0x0a, 0x00, 0x00, 0x00, 0xfe, 0x00, 0x56,
	0x54, 0x44, 0x52, 0x36, 0x31, 0x33, 0x30, 0x0a, 0x20, 0x20, 0x20, 0x20,
	0x00, 0x00, 0x00, 0x10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
	0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x41,
};

static struct drm_dsc_config vtdr6130_portal_dsc = {
	.dsc_version_major = 0x1,
	.dsc_version_minor = 0x1,
	.slice_height = 12,
	.slice_width = 540,
	.slice_count = 2,
	.bits_per_component = 8,
	.bits_per_pixel = 8 << 4,
	.block_pred_enable = true,
};

static inline struct vtdr6130_o2p *to_vtdr6130_o2p(struct drm_panel *panel)
{
	return container_of(panel, struct vtdr6130_o2p, panel);
}

static int vtdr6130_get_current_mode(struct vtdr6130_o2p *ctx)
{
	struct drm_connector *connector = ctx->connector;
	struct drm_crtc_state *crtc_state;
	int i;

	if (!connector || !connector->state || !connector->state->crtc)
		return 0;

	crtc_state = connector->state->crtc->state;

	for (i = 0; i < ARRAY_SIZE(vtdr6130_portal_modes); i++) {
		if (drm_mode_match(&crtc_state->mode,
				   &vtdr6130_portal_modes[i],
				   DRM_MODE_MATCH_TIMINGS | DRM_MODE_MATCH_CLOCK))
			return i;
	}

	return 0;
}

static void vtdr6130_reset(struct vtdr6130_o2p *ctx)
{
	gpiod_set_value_cansleep(ctx->reset_gpio, 0);
	usleep_range(20000, 21000);
	gpiod_set_value_cansleep(ctx->reset_gpio, 1);
	usleep_range(20000, 21000);
	gpiod_set_value_cansleep(ctx->reset_gpio, 0);
	usleep_range(20000, 21000);
}

static int vtdr6130_portal_init_sequence(struct vtdr6130_o2p *ctx)
{
	struct mipi_dsi_multi_context dsi_ctx = { .dsi = ctx->dsi };
	struct drm_dsc_picture_parameter_set pps;
	int cur_mode = vtdr6130_get_current_mode(ctx);
	bool is_120 = drm_mode_vrefresh(&vtdr6130_portal_modes[cur_mode]) == 120;
	u8 id[3] = { 0 };

	ctx->dsi->mode_flags |= MIPI_DSI_MODE_LPM;

	if (mipi_dsi_dcs_read(ctx->dsi, 0xda, &id[0], 1) == 1 &&
	    mipi_dsi_dcs_read(ctx->dsi, 0xdb, &id[1], 1) == 1 &&
	    mipi_dsi_dcs_read(ctx->dsi, 0xdc, &id[2], 1) == 1) {
		dev_info(&ctx->dsi->dev, "VTDR6130 panel ID: %02x %02x %02x\n",
			 id[0], id[1], id[2]);
	}

	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x03, 0x01);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x35, 0x00);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x53, 0x20);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x51, 0x0d, 0x75);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x59, 0x09);
	if (is_120)
		mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x6c, 0x00);
	else
		mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x6c, 0x01);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x6f, 0x02);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x70,
				     0x11, 0x00, 0x00, 0x89, 0x30, 0x80, 0x07, 0x80,
				     0x04, 0x38, 0x00, 0x08, 0x02, 0x1c, 0x02, 0x1c,
				     0x02, 0x00, 0x02, 0x0e, 0x00, 0x20, 0x00, 0xbb,
				     0x00, 0x07, 0x00, 0x0c, 0x0d, 0xb7, 0x0c, 0xb7,
				     0x18, 0x00, 0x10, 0xf0, 0x03, 0x0c, 0x20, 0x00,
				     0x06, 0x0b, 0x0b, 0x33, 0x0e, 0x1c, 0x2a, 0x38,
				     0x46, 0x54, 0x62, 0x69, 0x70, 0x77, 0x79, 0x7b,
				     0x7d, 0x7e, 0x01, 0x02, 0x01, 0x00, 0x09, 0x40,
				     0x09, 0xbe, 0x19, 0xfc, 0x19, 0xfa, 0x19, 0xf8,
				     0x1a, 0x38, 0x1a, 0x78, 0x1a, 0xb6, 0x2a, 0xb6,
				     0x2a, 0xf4, 0x2a, 0xf4, 0x4b, 0x34, 0x63, 0x74,
				     0x00, 0x00, 0x00, 0x00, 0x00, 0x00);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x72, 0x00);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xf0, 0xaa, 0x10);
	if (is_120) {
		mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x65, 0x04);
		mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xb1, 0x00, 0x12);
	} else {
		mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x65, 0x0b);
		mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xb1, 0x07, 0xb6);
	}
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xff, 0x5a, 0x80);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x65, 0x0a);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xf9, 0xa8);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xff, 0x5a, 0x81);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x65, 0x06);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xf3, 0x87);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x65, 0x09);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xf3, 0x00);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x65, 0x0a);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xf3, 0x10);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0x65, 0x10);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xf3, 0x10);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xf0, 0xaa, 0x00);
	mipi_dsi_dcs_write_seq_multi(&dsi_ctx, 0xff, 0x5a, 0x00);

	mipi_dsi_dcs_exit_sleep_mode_multi(&dsi_ctx);
	mipi_dsi_msleep(&dsi_ctx, 120);

	drm_dsc_pps_payload_pack(&pps, &vtdr6130_portal_dsc);
	mipi_dsi_picture_parameter_set_multi(&dsi_ctx, &pps);

	mipi_dsi_dcs_set_display_on_multi(&dsi_ctx);
	mipi_dsi_msleep(&dsi_ctx, 20);

	return dsi_ctx.accum_err;
}

static int vtdr6130_prepare(struct drm_panel *panel)
{
	struct vtdr6130_o2p *ctx = to_vtdr6130_o2p(panel);
	int ret;

	ret = regulator_bulk_enable(ARRAY_SIZE(panel_supplies), ctx->supplies);
	if (ret < 0) {
		dev_err(panel->dev, "failed to enable regulators: %d\n", ret);
		return ret;
	}

	vtdr6130_reset(ctx);

	ret = vtdr6130_portal_init_sequence(ctx);
	if (ret < 0) {
		gpiod_set_value_cansleep(ctx->reset_gpio, 1);
		regulator_bulk_disable(ARRAY_SIZE(panel_supplies), ctx->supplies);
		dev_err(panel->dev, "failed to initialize VTDR6130 panel: %d\n", ret);
		return ret;
	}

	ctx->prepared = true;
	return 0;
}

static int vtdr6130_disable(struct drm_panel *panel)
{
	struct vtdr6130_o2p *ctx = to_vtdr6130_o2p(panel);
	struct mipi_dsi_multi_context dsi_ctx = { .dsi = ctx->dsi };

	ctx->dsi->mode_flags &= ~MIPI_DSI_MODE_LPM;

	mipi_dsi_dcs_set_display_off_multi(&dsi_ctx);
	mipi_dsi_msleep(&dsi_ctx, 50);
	mipi_dsi_dcs_enter_sleep_mode_multi(&dsi_ctx);
	mipi_dsi_msleep(&dsi_ctx, 120);

	ctx->dsi->mode_flags |= MIPI_DSI_MODE_LPM;
	return dsi_ctx.accum_err;
}

static int vtdr6130_unprepare(struct drm_panel *panel)
{
	struct vtdr6130_o2p *ctx = to_vtdr6130_o2p(panel);

	ctx->prepared = false;
	gpiod_set_value_cansleep(ctx->reset_gpio, 1);
	regulator_bulk_disable(ARRAY_SIZE(panel_supplies), ctx->supplies);

	return 0;
}

static int vtdr6130_get_modes(struct drm_panel *panel,
			      struct drm_connector *connector)
{
	struct vtdr6130_o2p *ctx = to_vtdr6130_o2p(panel);
	const struct drm_edid *drm_edid;
	int i;

	for (i = 0; i < ARRAY_SIZE(vtdr6130_portal_modes); i++) {
		const struct drm_display_mode *m = &vtdr6130_portal_modes[i];
		struct drm_display_mode *mode;

		mode = drm_mode_duplicate(connector->dev, m);
		if (!mode)
			return -ENOMEM;

		mode->type = DRM_MODE_TYPE_DRIVER;
		if (i == 0)
			mode->type |= DRM_MODE_TYPE_PREFERRED;

		drm_mode_set_name(mode);
		drm_mode_probed_add(connector, mode);
	}

	drm_edid = drm_edid_alloc(vtdr6130_portal_edid,
				  sizeof(vtdr6130_portal_edid));
	if (drm_edid) {
		drm_edid_connector_update(connector, drm_edid);
		drm_edid_free(drm_edid);
	}

	connector->display_info.width_mm = 155;
	connector->display_info.height_mm = 87;
	connector->display_info.bpc = 8;
	ctx->connector = connector;

	return ARRAY_SIZE(vtdr6130_portal_modes);
}

static enum drm_panel_orientation vtdr6130_get_orientation(struct drm_panel *panel)
{
	struct vtdr6130_o2p *ctx = to_vtdr6130_o2p(panel);

	return ctx->orientation;
}

static const struct drm_panel_funcs vtdr6130_panel_funcs = {
	.disable = vtdr6130_disable,
	.prepare = vtdr6130_prepare,
	.unprepare = vtdr6130_unprepare,
	.get_modes = vtdr6130_get_modes,
	.get_orientation = vtdr6130_get_orientation,
};

static int vtdr6130_bl_update_status(struct backlight_device *bl)
{
	struct mipi_dsi_device *dsi = bl_get_data(bl);
	struct vtdr6130_o2p *ctx = mipi_dsi_get_drvdata(dsi);
	u16 brightness = backlight_get_brightness(bl);
	int ret;

	if (!ctx->prepared)
		return 0;

	if (brightness && VTDR6130_BL_MIN < bl->props.max_brightness) {
		brightness = VTDR6130_BL_MIN +
			DIV_ROUND_CLOSEST((brightness - 1) *
					  (bl->props.max_brightness - VTDR6130_BL_MIN),
					  bl->props.max_brightness - 1);
	}

	dsi->mode_flags &= ~MIPI_DSI_MODE_LPM;
	ret = mipi_dsi_dcs_set_display_brightness_large(dsi, brightness);
	dsi->mode_flags |= MIPI_DSI_MODE_LPM;

	return ret < 0 ? ret : 0;
}

static const struct backlight_ops vtdr6130_bl_ops = {
	.update_status = vtdr6130_bl_update_status,
};

static int vtdr6130_probe(struct mipi_dsi_device *dsi)
{
	struct device *dev = &dsi->dev;
	struct vtdr6130_o2p *ctx;
	const struct backlight_properties props = {
		.type = BACKLIGHT_RAW,
		.brightness = VTDR6130_BL_DEFAULT,
		.max_brightness = VTDR6130_BL_MAX,
	};
	int ret;

	ctx = devm_kzalloc(dev, sizeof(*ctx), GFP_KERNEL);
	if (!ctx)
		return -ENOMEM;

	ret = devm_regulator_bulk_get_const(dev, ARRAY_SIZE(panel_supplies),
					    panel_supplies, &ctx->supplies);
	if (ret < 0)
		return dev_err_probe(dev, ret, "failed to get regulators\n");

	ctx->reset_gpio = devm_gpiod_get(dev, "reset", GPIOD_OUT_LOW);
	if (IS_ERR(ctx->reset_gpio))
		return dev_err_probe(dev, PTR_ERR(ctx->reset_gpio),
				     "failed to get reset gpio\n");

	ctx->dsi = dsi;
	mipi_dsi_set_drvdata(dsi, ctx);

	drm_panel_init(&ctx->panel, dev, &vtdr6130_panel_funcs,
		       DRM_MODE_CONNECTOR_DSI);

	ret = of_drm_get_panel_orientation(dev->of_node, &ctx->orientation);
	if (ret < 0)
		return dev_err_probe(dev, ret, "failed to get panel orientation\n");

	ctx->panel.prepare_prev_first = true;
	ctx->panel.backlight = devm_backlight_device_register(dev, dev_name(dev),
							      dev, dsi,
							      &vtdr6130_bl_ops,
							      &props);
	if (IS_ERR(ctx->panel.backlight))
		return dev_err_probe(dev, PTR_ERR(ctx->panel.backlight),
				     "failed to create backlight\n");

	drm_panel_add(&ctx->panel);

	dsi->lanes = 4;
	dsi->format = MIPI_DSI_FMT_RGB888;
	dsi->mode_flags = MIPI_DSI_MODE_NO_EOT_PACKET |
			  MIPI_DSI_CLOCK_NON_CONTINUOUS |
			  MIPI_DSI_MODE_LPM;
	dsi->dsc = &vtdr6130_portal_dsc;

	ret = mipi_dsi_attach(dsi);
	if (ret < 0) {
		drm_panel_remove(&ctx->panel);
		return dev_err_probe(dev, ret, "failed to attach to DSI host\n");
	}

	return 0;
}

static void vtdr6130_remove(struct mipi_dsi_device *dsi)
{
	struct vtdr6130_o2p *ctx = mipi_dsi_get_drvdata(dsi);

	mipi_dsi_detach(dsi);
	drm_panel_remove(&ctx->panel);
}

static const struct of_device_id vtdr6130_of_match[] = {
	{ .compatible = "vtdr6130,odin2portal" },
	{ /* sentinel */ }
};
MODULE_DEVICE_TABLE(of, vtdr6130_of_match);

static struct mipi_dsi_driver vtdr6130_driver = {
	.probe = vtdr6130_probe,
	.remove = vtdr6130_remove,
	.driver = {
		.name = "panel-visionox-vtdr6130-o2p",
		.of_match_table = vtdr6130_of_match,
	},
};
module_mipi_dsi_driver(vtdr6130_driver);

MODULE_AUTHOR("Teguh Sobirin <teguh@sobir.in>");
MODULE_AUTHOR("TheWeaklessOne");
MODULE_DESCRIPTION("DRM driver for AYN Odin 2 Portal Visionox VTDR6130 AMOLED panel");
MODULE_LICENSE("GPL");
