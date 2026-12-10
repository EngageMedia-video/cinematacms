import { defineConfig, transformWithOxc } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import svgr from 'vite-plugin-svgr';
import { viteStaticCopy } from 'vite-plugin-static-copy';
import svgoConfig from './svgo.config.mjs';

const modernTrackVendorPackages = ['/node_modules/@tanstack/', '/node_modules/zustand/'];

/** The plugins that compile application source; design-system/vite.config.js builds with the same set. */
export function sourcePlugins() {
	return [
		// This codebase uses .js files for JSX (legacy Webpack convention).
		// Vite only parses .jsx/.tsx as JSX by default, so we need a
		// pre-transform plugin to handle .js files containing JSX before
		// Vite's own parser sees them.
		{
			name: 'treat-js-as-jsx',
			enforce: 'pre',
			async transform(code, id) {
				if (!id.match(/src\/.*\.js$/) || id.includes('node_modules')) return null;
				return transformWithOxc(code, id, {
					lang: 'jsx',
				});
			},
		},
		react({
			include: /\.(js|jsx)$/,
			babel: {
				plugins: ['styled-jsx/babel'],
			},
		}),
		svgr({
			include: '**/*.svg?react',
			svgrOptions: {
				plugins: ['@svgr/plugin-svgo', '@svgr/plugin-jsx'],
				ref: true,
				titleProp: true,
				svgoConfig,
			},
		}),
		tailwindcss(),
	];
}

export default defineConfig({
	plugins: [
		...sourcePlugins(),
		viteStaticCopy({
			targets: ['src/static/images', 'src/static/lib/Inter', 'src/static/lib/BarlowSemiCondensed'].map((src) => ({
				src,
				dest: '.',
				rename: { stripBase: 2 }, // strips `src/static/`
			})),
		}),
	],

	base: '/static/',

	server: {
		origin: 'http://localhost:5173',
		// Tell the HMR client to connect to the Vite dev server directly,
		// not to the Django host the page was loaded from.
		hmr: {
			host: 'localhost',
			port: 5173,
		},
	},

	// Handle JSX in .js files during dependency pre-bundling (dev server).
	optimizeDeps: {
		esbuildOptions: {
			loader: {
				'.js': 'jsx',
			},
		},
	},

	css: {
		lightningcss: {
			errorRecovery: true,
		},
		preprocessorOptions: {
			scss: {
				api: 'modern-compiler',
				// Silence expected deprecation warnings from legacy SCSS (not changing in this PR).
				silenceDeprecations: ['import', 'slash-div', 'color-functions'],
			},
		},
	},

	build: {
		outDir: 'build/production/static',
		manifest: true,
		// Include workspace packages in CJS→ESM conversion.
		// Vite resolves symlinks to real paths (packages/media-player/),
		// which don't match the default /node_modules/ pattern.
		commonjsOptions: {
			include: [/packages\/media-player/, /node_modules/],
		},
		rollupOptions: {
			external: ['video.js'],
			input: {
				base: 'src/entries/base.js',
				auth: 'src/entries/auth.js',
				signout: 'src/entries/signout.js',
				toast: 'src/entries/toast.js',
				tailwinds: 'src/static/css/tailwind.css',
				styles: 'src/static/css/styles.scss',
				search: 'src/entries/search.js',
				latest: 'src/entries/latest.js',
				featured: 'src/entries/featured.js',
				recommended: 'src/entries/recommended.js',
				members: 'src/entries/members.js',
				embed: 'src/entries/embed.js',
				'media-revamp': 'src/entries/media-revamp.js',
				playlist: 'src/entries/playlist.js',
				tags: 'src/entries/tags.js',
				categories: 'src/entries/categories.js',
				topics: 'src/entries/topics.js',
				languages: 'src/entries/languages.js',
				countries: 'src/entries/countries.js',
				'manage-media': 'src/entries/manage-media.js',
				'manage-users': 'src/entries/manage-users.js',
				'manage-comments': 'src/entries/manage-comments.js',
				'manage-film-impact': 'src/entries/manage-film-impact.js',
				'film-impact-review': 'src/entries/film-impact-review.js',
				'manage-film-impact-revamp': 'src/entries/manage-film-impact-revamp.js',
				'manage-uploads': 'src/entries/manage-uploads.js',
				'profile-home': 'src/entries/profile-home.js',
				'profile-revamp': 'src/entries/profile-revamp.js',
				'creator-analytics': 'src/entries/creator-analytics.js',
				history: 'src/entries/history.js',
				liked: 'src/entries/liked.js',
				'add-media': 'src/entries/add-media.js',
				'edit-media': 'src/entries/edit-media.js',
				'edit-profile': 'src/entries/edit-profile.js',
				contact: 'src/entries/contact.js',
				error: 'src/entries/error.js',
				'modern-demo': 'src/entries/modern-demo.js',
				notifications: 'src/entries/notifications.js',
				'index-revamp': 'src/entries/index-revamp.js',
			},
			output: {
				globals: {
					'video.js': 'videojs',
				},
				// Isolate modern-track libraries into a dedicated chunk.
				// If a legacy component accidentally imports these, the separate
				// chunk will appear in the build output, making the leak visible.
				// Without this, Rollup might merge them into a shared chunk
				// that gets loaded by every page (~15KB gzipped).
				manualChunks(id) {
					if (id.includes('/node_modules/video.js/')) {
						return 'videojs';
					}
					if (modernTrackVendorPackages.some((packagePath) => id.includes(packagePath))) {
						return 'modern-track-vendor';
					}
				},
			},
		},
	},
});
