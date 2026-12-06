// Evaluated in a live page by scripts/snapshot_design_templates.py. Clones the
// rendered body with each element's computed style written inline (only where
// it differs from the browser default or the inherited value) and every image
// inlined as a data URL, so the result renders without the site's CSS, scripts
// or network. Fixed elements become absolute at their on-screen position.
// Images are read through window.cmFetchImage, which the snapshot script
// exposes, so the page needs no cross-origin access of its own.
async ({ inlineMax, largeImageWidth, thumbnailWidth, quality }) => {
	const INHERITED = new Set([
		'color', 'font-family', 'font-size', 'font-weight', 'font-style', 'font-stretch', 'font-variant',
		'font-variant-numeric', 'font-variant-ligatures', 'font-feature-settings', 'line-height', 'letter-spacing',
		'word-spacing', 'text-align', 'text-transform', 'text-indent', 'white-space', 'white-space-collapse',
		'text-wrap', 'text-wrap-mode', 'word-break', 'overflow-wrap', 'visibility', 'cursor', 'list-style-type',
		'list-style-position', 'list-style-image', 'direction', 'text-rendering', '-webkit-font-smoothing', 'fill',
		'stroke', 'stroke-width', 'fill-opacity', 'stroke-linecap', 'stroke-linejoin', 'text-shadow', 'caret-color',
		'quotes', 'tab-size', 'hyphens', 'orphans', 'widows', 'border-collapse', 'border-spacing', 'empty-cells',
		'caption-side', 'font-kerning', 'font-optical-sizing', 'text-underline-position', '-webkit-text-fill-color',
		'-webkit-text-stroke-color', 'paint-order', 'color-scheme', 'image-rendering', 'pointer-events',
		'font-synthesis', 'font-palette', 'math-depth', 'text-size-adjust', '-webkit-text-size-adjust', 'line-break',
		'ruby-position', 'writing-mode', 'text-decoration-skip-ink', 'text-emphasis-color', 'text-emphasis-position',
		'text-emphasis-style', 'text-orientation', '-webkit-locale', '-webkit-border-horizontal-spacing',
		'-webkit-border-vertical-spacing', '-webkit-text-security', '-webkit-user-modify', 'user-select',
		'forced-color-adjust', 'print-color-adjust', 'dominant-baseline', 'text-anchor', 'clip-rule', 'fill-rule',
		'color-interpolation', 'color-rendering', 'shape-rendering', 'stroke-dasharray', 'stroke-dashoffset',
		'stroke-miterlimit', 'stroke-opacity', 'marker-start', 'marker-mid', 'marker-end', 'interpolate-size',
		'text-spacing-trim', 'text-autospace',
	]);
	const FOLLOWS_CURRENT_COLOR = new Set([
		'border-top-color', 'border-right-color', 'border-bottom-color', 'border-left-color', 'caret-color',
		'outline-color', 'column-rule-color', 'row-rule-color', 'text-decoration-color', 'text-emphasis-color',
		'-webkit-text-fill-color', '-webkit-text-stroke-color',
	]);
	// Elements whose user-agent style sets an inherited property, so an
	// inherited value must still be written on them.
	const OWN_UA_STYLE = new Set([
		'a', 'button', 'input', 'textarea', 'select', 'option', 'code', 'pre', 'kbd', 'samp', 'mark', 'th', 'legend',
	]);
	const KEPT_WEBKIT = ['-webkit-line-clamp', '-webkit-box-orient', '-webkit-text-fill-color', '-webkit-font-smoothing'];
	const SKIPPED_EXACT = new Set([
		'cursor', 'will-change', 'user-select', 'pointer-events', 'inline-size', 'block-size', 'perspective-origin',
		'transform-origin', 'd', 'cx', 'cy', 'r', 'rx', 'ry', 'x', 'y', 'touch-action', 'content-visibility',
	]);
	const SKIPPED_PREFIXES = [
		'transition', 'animation', 'min-inline', 'min-block', 'max-inline', 'max-block', 'margin-inline',
		'margin-block', 'padding-inline', 'padding-block', 'border-inline', 'border-block', 'inset-', 'scroll-',
		'overscroll', '--',
	];
	const isSkipped = (property) =>
		SKIPPED_EXACT.has(property) ||
		SKIPPED_PREFIXES.some((prefix) => property.startsWith(prefix)) ||
		(property.startsWith('-webkit-') && !KEPT_WEBKIT.includes(property));
	const DROPPED_TAGS = new Set(['SCRIPT', 'NOSCRIPT', 'LINK', 'META', 'STYLE', 'BASE', 'TEMPLATE', 'IFRAME', 'OBJECT']);
	const KEPT_ATTRIBUTE =
		/^(aria-|role$|href$|alt$|data-cm-slot$|viewBox$|d$|cx$|cy$|r$|rx$|ry$|x$|y$|x1$|x2$|y1$|y2$|points$|width$|height$|xmlns|fill$|stroke$|transform$|preserveAspectRatio$|type$|placeholder$|value$|colspan$|rowspan$|lang$|dir$|offset$|stop-color$|fill-rule$|clip-rule$|stroke-width$|stroke-linecap$|stroke-linejoin$|gradientUnits$|gradientTransform$|id$|xlink:href$|clip-path$|mask$)/;
	const SVG_ONLY_ATTRIBUTES = ['width', 'height', 'fill', 'stroke', 'd', 'x', 'y'];
	const SVG = 'http://www.w3.org/2000/svg';

	// Browser defaults come from bare elements in an unstyled frame.
	const frame = document.createElement('iframe');
	frame.style.cssText = 'position:absolute;width:0;height:0;border:0;visibility:hidden';
	document.documentElement.appendChild(frame);
	const blank = frame.contentDocument;
	blank.open();
	blank.write('<!doctype html><html><body></body></html>');
	blank.close();
	const defaults = new Map();
	const defaultStyle = (element) => {
		const isLink = element.localName === 'a' && element.hasAttribute('href');
		const key = element.namespaceURI + element.localName + (isLink ? '+href' : '');
		if (defaults.has(key)) return defaults.get(key);
		const probe = blank.createElementNS(element.namespaceURI, element.localName);
		if (element.localName === 'a') probe.setAttribute('href', '#');
		const inSvg = element.namespaceURI === SVG && element.localName !== 'svg';
		const host = inSvg ? blank.body.appendChild(blank.createElementNS(SVG, 'svg')) : blank.body;
		host.appendChild(probe);
		const computed = frame.contentWindow.getComputedStyle(probe);
		const style = { tag: element.localName, values: {} };
		for (const property of computed) style.values[property] = computed.getPropertyValue(property);
		defaults.set(key, style);
		return style;
	};

	const dataUrls = new Map();
	const readAsDataUrl = (blob) =>
		new Promise((resolve) => {
			const reader = new FileReader();
			reader.onload = () => resolve(reader.result);
			reader.readAsDataURL(blob);
		});
	// Small images and SVGs are inlined as they are; large ones are downscaled.
	const toDataUrl = async (url) => {
		if (!url || url.startsWith('data:')) return url;
		if (dataUrls.has(url)) return dataUrls.get(url);
		let dataUrl = null;
		try {
			const fetched = await window.cmFetchImage(new URL(url, location.href).href);
			if (!fetched) throw new Error(`not fetched: ${url}`);
			const bytes = Uint8Array.from(atob(fetched.base64), (character) => character.charCodeAt(0));
			const blob = new Blob([bytes], { type: fetched.type });
			if (blob.type === 'image/svg+xml' || blob.size < inlineMax) {
				dataUrl = await readAsDataUrl(blob);
			} else {
				const bitmap = await createImageBitmap(blob);
				const width = blob.size > 150000 ? largeImageWidth : thumbnailWidth;
				const scale = Math.min(1, width / bitmap.width);
				const canvas = document.createElement('canvas');
				canvas.width = Math.round(bitmap.width * scale);
				canvas.height = Math.round(bitmap.height * scale);
				canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
				dataUrl = canvas.toDataURL(blob.type === 'image/jpeg' ? 'image/jpeg' : 'image/webp', quality);
			}
		} catch {
			dataUrl = null;
		}
		dataUrls.set(url, dataUrl);
		return dataUrl;
	};
	const cssUrl = /url\((?:"((?:\\.|[^"\\])*)"|([^'")]+))\)/g;

	const inlineStyle = async (computed, base, parentComputed) => {
		const declarations = [];
		for (const property of computed) {
			if (isSkipped(property)) continue;
			let value = computed.getPropertyValue(property);
			const inherited = INHERITED.has(property);
			const sameAsParent = parentComputed && parentComputed.getPropertyValue(property) === value;
			if (FOLLOWS_CURRENT_COLOR.has(property) && value === computed.getPropertyValue('color')) continue;
			if (inherited && sameAsParent && (base.values[property] === undefined || !OWN_UA_STYLE.has(base.tag))) {
				continue;
			}
			if (!inherited && base.values[property] === value) continue;
			if (inherited && !parentComputed && base.values[property] === value) continue;
			if (value.includes('url(')) {
				for (const [, quoted, unquoted] of value.matchAll(cssUrl)) {
					await toDataUrl(quoted ?? unquoted);
				}
				value = value.replace(cssUrl, (expression, quoted, unquoted) => {
					const url = quoted ?? unquoted;
					if (url.startsWith('data:')) return expression;
					const dataUrl = dataUrls.get(url);
					return dataUrl ? `url("${dataUrl}")` : 'none';
				});
			}
			declarations.push(`${property}: ${value.replace(/"/g, "'")}`);
		}
		return declarations.join('; ');
	};

	const pseudoElement = async (element, which, parentComputed) => {
		const computed = getComputedStyle(element, which);
		const content = computed.getPropertyValue('content');
		if (!content || content === 'none' || content === 'normal' || computed.display === 'none') return null;
		const span = document.createElement('span');
		const text = content.match(/^"(.*)"$/s);
		if (text) span.textContent = text[1].replace(/\\"/g, '"');
		span.setAttribute('style', await inlineStyle(computed, defaultStyle(span), parentComputed));
		return span;
	};

	let elementCount = 0;
	const fixedElements = [];
	const clone = async (node, parentComputed) => {
		// A zero-width space keeps {{ from reading as a template placeholder.
		if (node.nodeType === Node.TEXT_NODE) return document.createTextNode(node.textContent.replace(/\{\{/g, '{​{'));
		if (node.nodeType !== Node.ELEMENT_NODE || DROPPED_TAGS.has(node.tagName)) return null;
		const computed = getComputedStyle(node);
		if (computed.display === 'none') return null;
		const isFixed = computed.position === 'fixed';
		elementCount++;
		const isSvg = node.namespaceURI === SVG;
		const tag = node.localName === 'video' || node.localName === 'canvas' ? 'div' : node.localName;
		const copy = isSvg ? document.createElementNS(node.namespaceURI, tag) : document.createElement(tag);
		for (const attribute of node.attributes) {
			if (KEPT_ATTRIBUTE.test(attribute.name) && (isSvg || !SVG_ONLY_ATTRIBUTES.includes(attribute.name))) {
				copy.setAttribute(attribute.name, attribute.value);
			}
		}
		if (tag === 'img') {
			const dataUrl = await toDataUrl(node.currentSrc || node.src);
			if (dataUrl) copy.setAttribute('src', dataUrl);
			copy.setAttribute('alt', node.alt || '');
		}
		let style = await inlineStyle(computed, defaultStyle(isSvg ? node : copy), isFixed ? bodyComputed : parentComputed);
		if (node.localName === 'video' && node.poster) {
			const poster = await toDataUrl(node.poster);
			if (poster) style += `; background: #000 url(${poster}) center / contain no-repeat`;
		}
		if (isFixed) {
			const box = node.getBoundingClientRect();
			style = style
				.replace(/(^|; )(position|top|left|right|bottom|inset|width|height): [^;]*/g, '')
				.replace(/^; /, '');
			style += `; position: absolute; left: ${box.left}px; top: ${box.top}px; width: ${box.width}px; height: ${box.height}px; right: auto; bottom: auto`;
			fixedElements.push(copy);
		}
		if (style) copy.setAttribute('style', style);
		if (node.localName === 'input' && node.value) copy.setAttribute('value', node.value);
		if (!isSvg) {
			const before = await pseudoElement(node, '::before', computed);
			if (before) copy.appendChild(before);
		}
		if (node.localName === 'textarea') {
			copy.textContent = node.value;
		} else if (node.localName !== 'video') {
			for (const child of node.childNodes) {
				const childCopy = await clone(child, computed);
				if (childCopy) copy.appendChild(childCopy);
			}
		}
		if (!isSvg) {
			const after = await pseudoElement(node, '::after', computed);
			if (after) copy.appendChild(after);
		}
		return copy;
	};

	const bodyComputed = getComputedStyle(document.body);
	const transparent = bodyComputed.backgroundColor === 'rgba(0, 0, 0, 0)';
	const background = transparent ? getComputedStyle(document.documentElement).backgroundColor : bodyComputed.backgroundColor;
	const root = document.createElement('div');
	const rootStyle = await inlineStyle(bodyComputed, defaultStyle(root), null);
	root.setAttribute(
		'style',
		`${rootStyle}; background-color: ${background}; margin: 0; width: ${innerWidth}px; position: relative; overflow: hidden`,
	);
	for (const child of [...document.body.childNodes]) {
		if (child === frame) continue;
		const copy = await clone(child, bodyComputed);
		if (copy) root.appendChild(copy);
	}
	frame.remove();
	for (const fixed of fixedElements) root.appendChild(fixed);
	const droppedImages = [...dataUrls].filter(([, dataUrl]) => !dataUrl).map(([url]) => url);
	return { html: root.outerHTML, elementCount, droppedImages };
};
