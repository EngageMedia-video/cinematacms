import globals from 'globals';
import reactHooks from 'eslint-plugin-react-hooks';

const legacyContextAccess = {
	selector: 'MemberExpression[property.name="_currentValue"]',
	message: 'Use useContext() instead of ._currentValue in modern track code.',
};

// Tailwind color utility with an arbitrary value, such as bg-[var(--body-bg-color)]
// or text-[#1F1F1F]. Sizing arbitrary values such as text-[11px] stay allowed.
const rawColorUtility =
	'/\\b(bg|text|border|ring|outline|divide|fill|stroke|shadow|caret|accent|decoration|placeholder|from|via|to)-\\[(var\\(--|#)/';

const inlineColorProperty =
	'Property[key.name=/^(color|backgroundColor|borderColor|borderTopColor|borderRightColor|borderBottomColor|borderLeftColor|outlineColor|fill|stroke|caretColor|accentColor|textDecorationColor|columnRuleColor)$/] > Literal[value=/var\\(--/]';

const semanticTokenMessage =
	'Use a semantic token utility, such as bg-bg-page or text-text-strong, instead of a raw CSS variable or color literal. See CODING_STANDARDS.md and docs/modern-track-color-system.md.';

const rawColorSelectors = [
	{ selector: `Literal[value=${rawColorUtility}]`, message: semanticTokenMessage },
	{ selector: `TemplateElement[value.raw=${rawColorUtility}]`, message: semanticTokenMessage },
	{ selector: inlineColorProperty, message: semanticTokenMessage },
];

// transition-all also animates layout properties and any property added later.
const transitionAllMessage =
	'Name the transitioned properties, such as transition-colors or transition-opacity, instead of transition-all.';
const transitionAllSelectors = [
	{ selector: 'Literal[value=/\\btransition-all\\b/]', message: transitionAllMessage },
	{ selector: 'TemplateElement[value.raw=/\\btransition-all\\b/]', message: transitionAllMessage },
];

// Remote data goes through TanStack Query, which handles caching, races and cancellation.
const fetchInEffectMessage = 'Load remote data with TanStack Query (useQuery or useMutation) instead of an Effect.';
const fetchInEffectSelectors = [
	{
		selector: "CallExpression[callee.name='useEffect'] CallExpression[callee.name='fetch']",
		message: fetchInEffectMessage,
	},
	{
		selector: "CallExpression[callee.name='useEffect'] CallExpression[callee.object.name='axios']",
		message: fetchInEffectMessage,
	},
];

// React's Rules of React, checked by the React Compiler lints in eslint-plugin-react-hooks.
// Existing violations are recorded in eslint-suppressions.json; new ones fail.
const rulesOfReact = Object.fromEntries(
	[
		'exhaustive-deps',
		'set-state-in-effect',
		'no-deriving-state-in-effects',
		'set-state-in-render',
		'purity',
		'immutability',
		'refs',
		'globals',
		'static-components',
		'use-memo',
		'error-boundaries',
		'component-hook-factories',
	].map((rule) => [`react-hooks/${rule}`, 'error'])
);

// tailwind.css carries a preflight reset that restyles the legacy SCSS around a legacy component.
const legacyTailwindImport = {
	selector: 'ImportDeclaration[source.value=/tailwind\\.css$/]',
	message: 'A legacy component must not import tailwind.css. Build the component under features/ instead.',
};

// templates/config/index.html defines MediaCMS; templates/root.html loads the video.js UMD build.
const pageGlobals = {
	MediaCMS: 'readonly',
	videojs: 'readonly',
};

export default [
	{
		ignores: ['build/**', 'node_modules/**', 'packages/**', 'config/**', 'scripts/**'],
	},

	{
		files: ['src/**/*.{js,jsx}'],
		languageOptions: {
			parserOptions: {
				ecmaFeatures: { jsx: true },
			},
		},
	},

	{
		files: [
			'src/features/**/*.{js,jsx}',
			'src/test/**/*.{js,jsx}',
			'.storybook/**/*.{js,jsx,mjs}',
			'vitest.config.js',
		],
		languageOptions: {
			globals: {
				...globals.browser,
				...globals.node,
				...globals.vitest,
				...pageGlobals,
			},
		},
		rules: {
			'no-undef': 'error',
		},
	},

	{
		files: ['src/features/**/*.{js,jsx}'],
		plugins: {
			'react-hooks': reactHooks,
		},
		rules: {
			'react-hooks/rules-of-hooks': 'error',
			...rulesOfReact,
			'no-restricted-imports': [
				'error',
				{
					paths: [
						{
							name: 'flux',
							message: 'Modern track must use Zustand, not Flux.',
						},
					],
					patterns: [
						{
							group: ['**/stores/*'],
							message: 'Modern track must use Zustand stores (useFooStore.js), not legacy Flux stores.',
						},
					],
				},
			],
			'no-restricted-syntax': [
				'error',
				legacyContextAccess,
				...rawColorSelectors,
				...transitionAllSelectors,
				...fetchInEffectSelectors,
			],
		},
	},

	// Test files assert on class strings instead of styling an interface.
	// NavigationMenuList is the documented sidebar bridge into legacy SCSS
	// variables; see docs/modern-track-color-system.md.
	{
		files: ['src/features/**/*.test.{js,jsx}', 'src/features/layout/Sidebar/navigation/NavigationMenuList.jsx'],
		rules: {
			'no-restricted-syntax': ['error', legacyContextAccess],
		},
	},

	// Keep legacy-only rules non-blocking until the migration changes their baseline.
	{
		files: ['src/static/js/pages/**/*.{js,jsx}', 'src/static/js/components/**/*.{js,jsx}'],
		languageOptions: {
			globals: {
				...globals.browser,
				...globals.node,
				...globals.vitest,
				...pageGlobals,
			},
		},
		rules: {
			'no-restricted-imports': [
				'warn',
				{
					paths: [
						{
							name: 'zustand',
							message:
								'Legacy components should not import Zustand. Use Flux stores or move to features/.',
						},
						{
							name: '@tanstack/react-query',
							message:
								'Legacy components should not import TanStack Query. Use axios directly or move to features/.',
						},
					],
				},
			],
			'no-restricted-syntax': ['error', legacyTailwindImport],
			'no-undef': 'error',
			'no-unused-vars': [
				'warn',
				{
					argsIgnorePattern: '^_',
					caughtErrorsIgnorePattern: '^_',
					varsIgnorePattern: '^_',
				},
			],
			'no-debugger': 'warn',
		},
	},
];
