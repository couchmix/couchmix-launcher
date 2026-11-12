#version 140

in mediump vec2 var_texcoord0;
in mediump vec4 var_color;

out vec4 out_fragColor;

uniform mediump sampler2D tex0;

void main()
{
    mediump vec4 t = texture(tex0, var_texcoord0);
    out_fragColor = vec4(t.rgb * var_color.rgb, t.a * var_color.a);
}
