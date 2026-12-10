import { cn } from '../../utils/classNames';
import {
	cloneElement,
	createContext,
	isValidElement,
	useContext,
	useEffect,
	useEffectEvent,
	useRef,
	useState,
} from 'react';
import { createPortal } from 'react-dom';

const DialogContext = createContext(null);
const FOCUSABLE_SELECTOR =
	'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function callHandler(handler, event) {
	if (typeof handler === 'function') {
		handler(event);
	}
}

function useDialogContext(componentName) {
	const context = useContext(DialogContext);

	if (!context) {
		throw new Error(`${componentName} must be used within Dialog.`);
	}

	return context;
}

function getFocusableElements(container) {
	if (!container) {
		return [];
	}

	return [...container.querySelectorAll(FOCUSABLE_SELECTOR)].filter(
		(element) => !element.hasAttribute('disabled') && element.getAttribute('aria-hidden') !== 'true'
	);
}

function focusDialogElement(container) {
	const [firstFocusable] = getFocusableElements(container);
	(firstFocusable ?? container)?.focus();
}

// The open dialogs, oldest first. Only the newest answers Escape and holds focus, so a
// confirmation can open over another dialog. Each entry also keeps the element that gets
// focus back when it closes.
const openLayers = [];

// The page is hidden and locked while any dialog is open, and given back when the last one
// closes, whatever order they close in: React runs a parent's cleanup before its child's.
const hiddenElements = new Map();
let pageLock = null;

function isTopLayer(layer) {
	return openLayers[openLayers.length - 1] === layer;
}

function hideElement(element) {
	const hidden = hiddenElements.get(element);
	if (hidden) {
		hidden.count += 1;
		return;
	}

	hiddenElements.set(element, {
		count: 1,
		ariaHidden: element.getAttribute('aria-hidden'),
		inert: element.hasAttribute('inert'),
	});
	element.setAttribute('aria-hidden', 'true');
	element.setAttribute('inert', '');
}

function revealElement(element) {
	const hidden = hiddenElements.get(element);
	if (!hidden || --hidden.count > 0) {
		return;
	}

	hiddenElements.delete(element);
	if (hidden.ariaHidden === null) {
		element.removeAttribute('aria-hidden');
	} else {
		element.setAttribute('aria-hidden', hidden.ariaHidden);
	}

	if (!hidden.inert) {
		element.removeAttribute('inert');
	}
}

function lockPage() {
	if (pageLock) {
		pageLock.count += 1;
		return;
	}

	// .page-main-wrap has will-change:padding-left which creates a stacking
	// context and breaks fixed positioning for portal children.
	const pageMainWrap = document.querySelector('.page-main-wrap');
	pageLock = {
		count: 1,
		overflow: document.body.style.overflow,
		pageMainWrap,
		willChange: pageMainWrap?.style.willChange ?? '',
	};
	document.body.style.overflow = 'hidden';
	if (pageMainWrap) {
		pageMainWrap.style.willChange = 'auto';
	}
}

function unlockPage() {
	if (!pageLock || --pageLock.count > 0) {
		return;
	}

	document.body.style.overflow = pageLock.overflow;
	if (pageLock.pageMainWrap) {
		pageLock.pageMainWrap.style.willChange = pageLock.willChange;
	}
	pageLock = null;
}

export function Dialog({ children, open, defaultOpen = false, onOpenChange }) {
	const [internalOpen, setInternalOpen] = useState(defaultOpen);
	const [layer] = useState(() => ({ returnFocusTo: null }));
	const isControlled = open !== undefined;
	const isOpen = isControlled ? open : internalOpen;

	function setOpen(nextOpen) {
		if (!isControlled) {
			setInternalOpen(nextOpen);
		}

		onOpenChange?.(nextOpen);
	}

	// An effect event reads the latest onOpenChange, so a close rule that
	// depends on state set after the dialog opened still applies on Escape.
	const handleKeyDown = useEffectEvent((event) => {
		// An inner widget (e.g. an open Dropdown menu) marks the Escape it consumed, and a
		// dialog opened over this one takes the Escape first.
		const covered = openLayers.length > 0 && !isTopLayer(layer);
		if (event.key === 'Escape' && !event.defaultPrevented && !covered) {
			setOpen(false);
		}
	});

	useEffect(() => {
		if (!isOpen) {
			return undefined;
		}

		document.addEventListener('keydown', handleKeyDown);
		return () => document.removeEventListener('keydown', handleKeyDown);
	}, [isOpen]);

	return <DialogContext.Provider value={{ isOpen, setOpen, layer }}>{children}</DialogContext.Provider>;
}

export function DialogTrigger({ children }) {
	const { isOpen, setOpen } = useDialogContext('DialogTrigger');

	if (!isValidElement(children)) {
		throw new Error('DialogTrigger expects a single valid React element child.');
	}

	return cloneElement(children, {
		'aria-expanded': isOpen,
		'aria-haspopup': 'dialog',
		'data-state': isOpen ? 'open' : 'closed',
		onClick: (event) => {
			callHandler(children.props.onClick, event);

			if (!event.defaultPrevented) {
				setOpen(true);
			}
		},
	});
}

export function DialogClose({ children }) {
	const { isOpen, setOpen } = useDialogContext('DialogClose');

	if (!isValidElement(children)) {
		throw new Error('DialogClose expects a single valid React element child.');
	}

	return cloneElement(children, {
		'aria-expanded': isOpen,
		'data-state': isOpen ? 'open' : 'closed',
		onClick: (event) => {
			callHandler(children.props.onClick, event);

			if (!event.defaultPrevented) {
				setOpen(false);
			}
		},
	});
}

export function DialogContent({
	children,
	className = '',
	containerClassName = '',
	overlayClassName = '',
	fullScreen = false,
	'aria-label': ariaLabel = 'Dialog',
	closeOnOverlayClick = true,
	...props
}) {
	const { isOpen, setOpen, layer } = useDialogContext('DialogContent');
	const contentRef = useRef(null);
	const portalNodeRef = useRef(null);

	if (!portalNodeRef.current && typeof document !== 'undefined') {
		portalNodeRef.current = document.createElement('div');
	}

	useEffect(() => {
		const portalNode = portalNodeRef.current;

		if (!portalNode || typeof document === 'undefined') {
			return undefined;
		}

		document.body.appendChild(portalNode);

		return () => {
			portalNode.remove();
		};
	}, []);

	useEffect(() => {
		if (!isOpen) {
			return undefined;
		}

		const content = contentRef.current;
		layer.returnFocusTo = document.activeElement instanceof HTMLElement ? document.activeElement : null;
		openLayers.push(layer);
		focusDialogElement(contentRef.current);

		function handleFocusIn(event) {
			if (!isTopLayer(layer) || !contentRef.current || contentRef.current.contains(event.target)) {
				return;
			}

			focusDialogElement(contentRef.current);
		}

		function handleTabKey(event) {
			if (event.key !== 'Tab' || !isTopLayer(layer) || !contentRef.current) {
				return;
			}

			const focusableElements = getFocusableElements(contentRef.current);
			if (!focusableElements.length) {
				event.preventDefault();
				contentRef.current.focus();
				return;
			}

			const firstFocusable = focusableElements[0];
			const lastFocusable = focusableElements[focusableElements.length - 1];

			if (event.shiftKey && document.activeElement === firstFocusable) {
				event.preventDefault();
				lastFocusable.focus();
			}

			if (!event.shiftKey && document.activeElement === lastFocusable) {
				event.preventDefault();
				firstFocusable.focus();
			}
		}

		const siblings = [...document.body.children].filter((element) => element !== portalNodeRef.current);
		siblings.forEach(hideElement);
		lockPage();

		document.addEventListener('focusin', handleFocusIn);
		document.addEventListener('keydown', handleTabKey);

		return () => {
			document.removeEventListener('focusin', handleFocusIn);
			document.removeEventListener('keydown', handleTabKey);

			const index = openLayers.indexOf(layer);
			const layerAbove = openLayers[index + 1];
			openLayers.splice(index, 1);
			siblings.forEach(revealElement);
			unlockPage();

			// Closing under a dialog that is still open, as when both close at once, hands
			// the focus target on: the one above would otherwise return focus into this one.
			if (layerAbove) {
				if (content?.contains(layerAbove.returnFocusTo)) {
					layerAbove.returnFocusTo = layer.returnFocusTo;
				}
				return;
			}

			if (layer.returnFocusTo?.isConnected) {
				layer.returnFocusTo.focus();
			}
		};
	}, [isOpen, layer]);

	if (!isOpen || typeof document === 'undefined' || !portalNodeRef.current) {
		return null;
	}

	return createPortal(
		// z-[70] sits above the legacy topbar (z-[60]). Some legacy SCSS in
		// src/static/ uses much higher z-indexes (the topbar mobile menu and
		// a couple of popup-fullscreen surfaces). If a consumer needs to
		// overlay one of those, override by passing the matching value via
		// `overlayClassName` and a peer class on the content wrapper.
		<div
			className={
				fullScreen
					? undefined
					: cn('fixed inset-0 z-[70] flex items-center justify-center p-4', containerClassName)
			}
			style={fullScreen ? { position: 'fixed', inset: 0, zIndex: 70 } : undefined}
		>
			{!fullScreen && (
				<div
					aria-hidden="true"
					data-dialog-overlay
					className={cn(
						'absolute inset-0',
						// Fallback to a literal color: the --bg-overlay token chains
						// through legacy theme SCSS vars that aren't loaded on every page,
						// which would otherwise leave the overlay transparent.
						overlayClassName ||
							'bg-[color-mix(in_srgb,var(--bg-overlay,#011c34)_70%,transparent)] dark:opacity-80'
					)}
					onClick={() => {
						if (closeOnOverlayClick) {
							setOpen(false);
						}
					}}
				/>
			)}

			<div
				{...props}
				ref={contentRef}
				role="dialog"
				aria-modal="true"
				aria-label={ariaLabel}
				tabIndex={-1}
				data-state="open"
				className={fullScreen ? cn('outline-none', className) : cn('relative z-10 outline-none', className)}
				style={
					fullScreen
						? { position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, width: '100%', height: '100%' }
						: undefined
				}
			>
				{children}
			</div>
		</div>,
		portalNodeRef.current
	);
}

Dialog.Trigger = DialogTrigger;
Dialog.Close = DialogClose;
Dialog.Content = DialogContent;
