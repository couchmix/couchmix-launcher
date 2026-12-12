import { defineCollection } from 'astro:content';
import { glob } from 'astro/loaders';
import { docsSchema } from '@astrojs/starlight/schema';

export const collections = {
  docs: defineCollection({
    // Include the docs/ directory in each URL. The rest of the site can use Astro pages.
    loader: glob({ base: './src/content', pattern: 'docs/**/*.{md,mdx}' }),
    schema: docsSchema(),
  }),
};
