import { defineConfig } from 'astro/config';
import sitemap from '@astrojs/sitemap';
import starlight from '@astrojs/starlight';

const site = 'https://developer.couchmix.gg';
const socialImage = new URL('/og-card.png', site).href;

export default defineConfig({
  site,
  vite: {
    server: {
      fs: { allow: ['.', '../website/assets', '../dev/kit/starter/cover.png'] },
    },
  },
  devToolbar: { enabled: false },
  integrations: [
    sitemap({ filter: (url) => new URL(url).pathname !== '/' }),
    starlight({
      title: 'Couchmix Docs',
      favicon: '/favicon.svg',
      head: [
        { tag: 'link', attrs: { rel: 'icon', type: 'image/png', sizes: '48x48', href: '/favicon.png' } },
        { tag: 'link', attrs: { rel: 'apple-touch-icon', href: '/apple-touch-icon.png' } },
        { tag: 'meta', attrs: { property: 'og:image', content: socialImage } },
        { tag: 'meta', attrs: { property: 'og:image:width', content: '1200' } },
        { tag: 'meta', attrs: { property: 'og:image:height', content: '630' } },
        { tag: 'meta', attrs: { property: 'og:image:alt', content: 'Couchmix. A modern, open console for players and builders.' } },
        { tag: 'meta', attrs: { name: 'twitter:image', content: socialImage } },
      ],
      social: [
        { icon: 'github', label: 'GitHub', href: 'https://github.com/couchmix/couchmix-launcher' },
        { icon: 'discord', label: 'Discord', href: 'https://discord.gg/couchmix' },
      ],
      customCss: ['./src/styles/docs.css'],
      components: {
        SiteTitle: './src/components/SiteTitle.astro',
        SocialIcons: './src/components/SocialIcons.astro',
      },
      expressiveCode: {
        styleOverrides: { borderRadius: '0.65rem' },
        defaultProps: { frame: 'none', wrap: true },
      },
      sidebar: [
        {
          label: 'Get started',
          items: [
            { label: 'Quickstart', slug: 'docs' },
            'docs/start/install',
            'docs/start/pair',
            'docs/start/first-game',
          ],
        },
        {
          label: 'Build a game',
          items: [
            'docs/build/existing',
            'docs/build/sdl3',
            'docs/build/godot',
            'docs/build/defold',
            'docs/build/rust',
            'docs/build/dotnet',
            'docs/build/native',
            'docs/build/web',
            { label: 'Multiple games in one repo', slug: 'docs/build/multiple-games' },
          ],
        },
        { label: 'Playtest', items: ['docs/develop/playtest', 'docs/develop/debug'] },
        {
          label: 'Publish',
          items: [
            'docs/publish/package',
            'docs/publish/release',
            'docs/publish/workflows',
            'docs/publish/discovery',
            'docs/publish/updates',
          ],
        },
        {
          label: 'Reference',
          items: [
            'docs/reference/cli',
            'docs/reference/manifest',
            'docs/reference/config',
            'docs/reference/runtime',
            'docs/reference/controllers',
            'docs/reference/storage',
            'docs/reference/hardware',
          ],
        },
      ],
    }),
  ],
});
