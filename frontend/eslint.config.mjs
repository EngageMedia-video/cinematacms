import globals from 'globals';
import reactHooks from 'eslint-plugin-react-hooks';
import analyticsCoverage from '../docs/technical/analytics-coverage.json' with { type: 'json' };

const legacyContextAccess = {
	selector: 'MemberExpression[property.name="_currentValue"]',
	message: 'Use use(SomeContext) instead of ._currentValue in modern track code.',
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
		selector:
			"CallExpression:matches([callee.name='useEffect'], [callee.property.name='useEffect']) CallExpression:matches([callee.name=/^(fetch|axios)$/], [callee.object.name='axios'])",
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

// The checkable rules from Vercel's React skills (vercel-labs/agent-skills:
// react-best-practices, composition-patterns). The id in each message names the rule.
const componentFunction =
	':matches(FunctionDeclaration[id.name=/^[A-Z]/], VariableDeclarator[id.name=/^[A-Z]/] > ArrowFunctionExpression, VariableDeclarator[id.name=/^[A-Z]/] > CallExpression > :matches(ArrowFunctionExpression, FunctionExpression))';
const reactBestPracticeSelectors = [
	{
		selector: "CallExpression[callee.name='useContext'], CallExpression[callee.property.name='useContext']",
		message:
			'React 19 reads context with use(SomeContext), which also works after an early return. (react19-no-forwardref)',
	},
	{
		selector:
			'JSXAttribute[name.name=/^render[A-Z]/] > JSXExpressionContainer > ArrowFunctionExpression[params.length=0]',
		message:
			'A render prop that takes no arguments is static structure. Pass it as children. (patterns-children-over-render-props)',
	},
	{
		selector: "ImportSpecifier[imported.name='forwardRef'], MemberExpression[property.name='forwardRef']",
		message:
			'React 19 passes ref as a regular prop. Accept ref in props instead of forwardRef. (react19-no-forwardref)',
	},
	{
		selector: `${componentFunction} :matches(FunctionDeclaration[id.name=/^[A-Z]/], VariableDeclarator[id.name=/^[A-Z]/] > ArrowFunctionExpression)`,
		message:
			'A component defined inside another remounts on every render. Define it at module level and pass props. (rerender-no-inline-components)',
	},
	{
		selector: `${componentFunction} > ObjectPattern > Property > AssignmentPattern[right.type=/^(ArrayExpression|ObjectExpression|ArrowFunctionExpression|FunctionExpression)$/]`,
		message:
			'A literal default prop is a new value on every render and breaks memo and Effect dependencies. Hoist it to a module-level constant. (rerender-memo-with-default-value)',
	},
	{
		selector: "CallExpression[callee.name='useState'][arguments.0.type=/^(CallExpression|NewExpression)$/]",
		message:
			'This initial value is computed on every render. Pass a function: useState(() => value). (rerender-lazy-state-init)',
	},
	{
		selector:
			"CallExpression[callee.name='useMemo'] > ArrowFunctionExpression:first-child[body.type=/^(LogicalExpression|BinaryExpression|Identifier|MemberExpression|UnaryExpression|Literal|ConditionalExpression)$/]:not(:has(CallExpression)):not(:has(NewExpression))",
		message:
			'Compute a simple expression during render instead of wrapping it in useMemo. (rerender-simple-expression-in-memo)',
	},
	{
		selector:
			"JSXExpressionContainer > LogicalExpression[operator='&&'][left.type='MemberExpression'][left.property.name='length'], JSXExpressionContainer > LogicalExpression[operator='&&'][left.type='Identifier'][left.name=/^(count|total|length)$|(Count|Length)$/]",
		message:
			'A number on the left of && renders 0. Compare it: {items.length > 0 && ...}. (rendering-conditional-render)',
	},
	{
		selector:
			"CallExpression[callee.property.name=/^(sort|reverse)$/]:not([callee.object.type='ArrayExpression']):not([callee.object.callee.property.name=/^(slice|concat|map|filter|flatMap|from|keys|values|entries|split)$/])",
		message:
			'sort() and reverse() mutate the array, which may be props or state. Copy it first: [...items].sort(). (js-tosorted-immutable)',
	},
	{
		selector:
			"CallExpression[callee.property.name='addEventListener'][arguments.0.value=/^(touchstart|touchmove|wheel|mousewheel)$/][arguments.length=2]",
		message:
			'Pass { passive: true } to touch and wheel listeners that do not call preventDefault(). (client-passive-event-listeners)',
	},
	{
		selector:
			"MemberExpression[object.name=/^(localStorage|sessionStorage)$/]:not(TryStatement > BlockStatement *), MemberExpression[object.name='window'][property.name=/^(localStorage|sessionStorage)$/]:not(TryStatement > BlockStatement *)",
		message:
			'Storage access throws in private mode and when storage is full. Wrap it in try/catch. (client-localstorage-schema)',
	},
	{
		selector:
			"ImportExpression:not([source.type='Literal']):not([source.type='TemplateLiteral'][source.expressions.length=0])",
		message:
			'The bundler cannot follow an import() built from a variable. Map each case to a literal import(). (bundle-analyzable-paths)',
	},
	{
		selector: `${componentFunction} Literal[regex]`,
		message: 'This regex is recreated on every render. Hoist it to module scope. (js-hoist-regexp)',
	},
	{
		selector: ":function NewExpression[callee.object.name='Intl']",
		message: 'Intl formatters are expensive to create. Create it once at module scope. (js-hoist-intl)',
	},
	{
		selector:
			"CallExpression[callee.property.name='filter'][arguments.0.name='Boolean'][callee.object.callee.property.name='map']",
		message: 'Use flatMap((x) => (keep ? [value] : [])) instead of map().filter(Boolean). (js-flatmap-filter)',
	},
];

// The checkable accessibility rules from Vercel's building-components and
// web-design-guidelines skills.
const hasAttribute = (name) => `:has(> JSXAttribute[name.name=${name}])`;
const accessibilitySelectors = [
	{
		selector: `JSXOpeningElement[name.name=/^(div|span|li|p|td|section|article|img)$/]${hasAttribute("'onClick'")}:not(${hasAttribute("'role'")})`,
		message:
			'A clickable div or span cannot be reached by keyboard. Use <button> for actions and <a href> for navigation; give a backdrop role="presentation". (semantic-html-first)',
	},
	{
		selector:
			"JSXOpeningElement[name.name=/^(div|span|a)$/] > JSXAttribute[name.name='role'][value.value=/^(button|link)$/]",
		message:
			'Use <button> or <a href> instead of role="button" or role="link" on another element. (aria-semantic-html)',
	},
	{
		selector:
			"JSXOpeningElement[name.name=/^(button|a|input|select|textarea)$/] > JSXAttribute[name.name='aria-hidden']:not([value.expression.value=false]):not([value.value='false'])",
		message: 'Do not hide a focusable element from assistive technology. (aria-hidden-focusable)',
	},
	{
		selector: `JSXOpeningElement[name.name='img']:not(${hasAttribute("'alt'")}):not(:has(JSXSpreadAttribute))`,
		message: 'Give every <img> an alt, or alt="" when it is decorative. (img-alt)',
	},
	{
		selector: `JSXOpeningElement[name.name=/^(input|textarea|select)$/]:not(:has(> JSXAttribute[name.name='type'][value.value='hidden'])):not(:has(JSXSpreadAttribute)):not(${hasAttribute('/^(id|aria-label|aria-labelledby)$/')}):not(JSXElement[openingElement.name.name='label'] *)`,
		message:
			'Label this control: wrap it in <label>, give it an id for <label htmlFor>, or set aria-label. (form-control-label)',
	},
	{
		// A checkbox or radio value is form data; its state is checked, not value.
		selector: `JSXOpeningElement[name.name=/^(input|textarea|select)$/]:not(:has(> JSXAttribute[name.name='type'][value.value=/^(hidden|checkbox|radio)$/]))${hasAttribute("'value'")}:not(${hasAttribute('/^(onChange|readOnly)$/')}):not(:has(JSXSpreadAttribute))`,
		message:
			'A control with value needs onChange or readOnly; use defaultValue for an uncontrolled one. (controlled-input)',
	},
	{
		selector: `JSXElement[openingElement.name.name='button']:not(:has(JSXText[value=/\\S/])):not(:has(> JSXExpressionContainer)):not(:has(JSXElement > JSXExpressionContainer)):not(:has(JSXFragment > JSXExpressionContainer)):not(:has(JSXAttribute[name.name=/^(aria-label|aria-labelledby|title|label)$/])):not(:has(JSXAttribute[name.name='alt'][value.value=/\\S/])):not(:has(JSXSpreadAttribute))`,
		message: 'An icon-only button needs aria-label. (icon-button-label)',
	},
	{
		selector: "JSXAttribute[name.name='autoFocus']",
		message:
			'autoFocus moves screen readers and mobile keyboards unexpectedly. Focus from an Effect or event when needed. (autofocus)',
	},
	{
		selector: "JSXAttribute[name.name='onPaste'] CallExpression[callee.property.name='preventDefault']",
		message: 'Do not block paste. (never-block-paste)',
	},
];

// The coverage contract finds event names by reading literals, so a name built at
// run time escapes it. Every event name must be registered in analytics-coverage.json.
const analyticsEvents = analyticsCoverage.features.flatMap((feature) => feature.events);
// pageview takes a route slug, not an event name, so only track is checked.
const trackerCall = "CallExpression[callee.object.property.name='CinemataAnalytics'][callee.property.name='track']";
const analyticsSelectors = [
	{
		selector: `${trackerCall}:not([arguments.0.type='Literal']):not([arguments.0.type='ConditionalExpression'][arguments.0.consequent.type='Literal'][arguments.0.alternate.type='Literal'])`,
		message: 'Pass the analytics event name as a string literal, or a ternary of literals.',
	},
	{
		selector: `:matches(${trackerCall} > Literal.arguments:first-child, ${trackerCall} > ConditionalExpression.arguments:first-child > Literal)[value!=/^(${analyticsEvents.join('|')})$/]`,
		message: 'Register this analytics event in docs/technical/analytics-coverage.json.',
	},
	{
		selector: "CallExpression > MemberExpression.callee[object.property.name='CinemataAnalytics'][optional=false]",
		message: 'The tracker loads only when analytics is on. Call it as window.CinemataAnalytics?.track(...).',
	},
];

// Raw HTML reaches React only as { __html: DOMPurify.sanitize(html) }, written where it is
// passed, so a reader sees the sanitizer at the point of use. A JSX spread ({...props}) can
// still carry dangerouslySetInnerHTML past these selectors.
const htmlKey = ":matches([key.name='__html'], [key.value='__html'])";
const sanitizeCall =
	"[type='CallExpression'][callee.computed=false][callee.object.name='DOMPurify'][callee.property.name='sanitize']";
const inlineHtmlObject = `ObjectExpression[properties.length=1]:has(> Property[computed=false]${htmlKey})`;
const rawHtmlMessage = 'Pass raw HTML as dangerouslySetInnerHTML={{ __html: DOMPurify.sanitize(html) }}.';
const rawHtmlSelectors = [
	{
		selector: `ObjectExpression > Property${htmlKey}:not(:has(> ${sanitizeCall}.value))`,
		message: rawHtmlMessage,
	},
	{
		// esquery never matches a multi-step :has(> A > B), so the container carries the check.
		selector: `JSXAttribute[name.name='dangerouslySetInnerHTML']:not(:has(> JSXExpressionContainer)), JSXAttribute[name.name='dangerouslySetInnerHTML'] > JSXExpressionContainer:not(:has(> ${inlineHtmlObject}.expression))`,
		message: rawHtmlMessage,
	},
	{
		selector: `ObjectExpression > Property:matches([key.name='dangerouslySetInnerHTML'], [key.value='dangerouslySetInnerHTML']):not(:has(> ${inlineHtmlObject}.value))`,
		message: rawHtmlMessage,
	},
];

// tailwind.css carries a preflight reset that restyles the legacy SCSS around a legacy component.
const featureSelectorsExceptRawColor = [
	legacyContextAccess,
	...rawHtmlSelectors,
	...transitionAllSelectors,
	...fetchInEffectSelectors,
	...reactBestPracticeSelectors,
	...accessibilitySelectors,
	...analyticsSelectors,
];

const legacyTailwindImport = {
	selector: 'ImportDeclaration[source.value=/tailwind\\.css$/]',
	message: 'A legacy component must not import tailwind.css. Build the component under features/ instead.',
};

// A leading underscore marks a binding as deliberately unused.
const unusedVarsOptions = {
	argsIgnorePattern: '^_',
	caughtErrorsIgnorePattern: '^_',
	varsIgnorePattern: '^_',
};

// templates/config/index.html defines MediaCMS; templates/root.html loads the video.js UMD build.
const pageGlobals = {
	MediaCMS: 'readonly',
	videojs: 'readonly',
};

export default [
	{
		ignores: ['build/**', 'node_modules/**', 'packages/*/dist/**', 'config/**', 'scripts/**'],
	},

	{
		files: ['src/**/*.{js,jsx}', 'design-system/**/*.{js,jsx}'],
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
			'design-system/**/*.{js,jsx}',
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
			'no-restricted-syntax': ['error', ...rawHtmlSelectors],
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
							// src/features/shared/stores/ holds the modern Zustand stores.
							group: ['**/stores/*', '!**/shared/stores/*'],
							message: 'Modern track must use Zustand stores (useFooStore.js), not legacy Flux stores.',
						},
						{
							regex: '(^|/)static/js(/|$)',
							message:
								'Modern track must not import from legacy src/static/js/. Move the code into src/features/shared/ and import it from there. See CODING_STANDARDS.md.',
						},
					],
				},
			],
			'no-restricted-syntax': ['error', ...rawColorSelectors, ...featureSelectorsExceptRawColor],
			'no-unused-vars': ['error', unusedVarsOptions],
			'prefer-regex-literals': 'error',
		},
	},

	// Test files assert on class strings instead of styling an interface.
	{
		files: ['src/features/**/*.test.{js,jsx}'],
		rules: {
			'no-restricted-syntax': ['error', legacyContextAccess, ...rawHtmlSelectors],
		},
	},

	// Bridges into legacy SCSS variables skip only the raw-color selectors;
	// see docs/modern-track-color-system.md.
	{
		files: ['src/features/layout/Sidebar/navigation/NavigationMenuList.jsx'],
		rules: {
			'no-restricted-syntax': ['error', ...featureSelectorsExceptRawColor],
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
			'no-restricted-syntax': ['error', legacyTailwindImport, ...rawHtmlSelectors, ...analyticsSelectors],
			'no-undef': 'error',
			'no-unused-vars': ['warn', unusedVarsOptions],
			'no-debugger': 'warn',
		},
	},

	// The rest of the legacy track, the page entry points, and the workspace packages.
	// Violations that predate these rules are listed in eslint-suppressions.json; new ones fail.
	{
		files: ['src/static/js/**/*.{js,jsx}', 'src/entries/**/*.{js,jsx}', 'packages/**/*.{js,jsx,mjs}'],
		ignores: ['src/static/js/pages/**', 'src/static/js/components/**'],
		languageOptions: {
			globals: {
				...globals.browser,
				...globals.node,
				...globals.vitest,
				...pageGlobals,
			},
		},
		rules: {
			'no-restricted-syntax': ['error', ...rawHtmlSelectors, ...analyticsSelectors],
			'no-undef': 'error',
			'no-unused-vars': ['error', unusedVarsOptions],
		},
	},

	// Tests call the tracker directly to check it.
	{
		files: ['src/static/js/**/*.test.js', 'src/entries/**/*.test.js'],
		ignores: ['src/static/js/pages/**', 'src/static/js/components/**'],
		rules: {
			'no-restricted-syntax': ['error', ...rawHtmlSelectors],
		},
	},

	// static/js/cinemata-analytics.js is a Django static script outside frontend/, so
	// lint:static runs ESLint from the repository root, where this pattern matches it.
	{
		files: ['static/js/cinemata-analytics.js'],
		languageOptions: {
			sourceType: 'script',
			globals: globals.browser,
		},
		rules: {
			'no-undef': 'error',
			'no-unused-vars': ['error', unusedVarsOptions],
		},
	},
];
