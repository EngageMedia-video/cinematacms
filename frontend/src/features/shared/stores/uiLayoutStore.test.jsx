import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

// These tests run against the real legacy LayoutStore and ThemeStore, which read
// window.MediaCMS when they are first imported, so every module loads after it is set.
let bridge;
let useUiLayoutStore;
let useSidebarVisible;
let useThemeLogo;
let useThemeSwitcher;
let TopbarSidebarToggle;

beforeAll(async () => {
	window.localStorage.clear();
	const { ensureSidebarStoryMediaCMS } = await import('../../layout/Sidebar/storybook/sidebarStoryHelpers.jsx');
	ensureSidebarStoryMediaCMS('light');
	window.MediaCMS.site.logo = {
		desktop: { img: '/static/images/logo-desktop.png' },
		mobile: { img: '/static/images/logo-mobile.png' },
	};

	bridge = await import('./legacyUiLayoutBridge.js');
	useUiLayoutStore = (await import('./uiLayoutStore.js')).default;
	({ useSidebarVisible } = await import('../../layout/topbar/useSidebarVisible.js'));
	({ useThemeLogo } = await import('../../layout/topbar/useThemeLogo.js'));
	({ useThemeSwitcher } = await import('../../layout/Sidebar/theme/hooks/useThemeSwitcher.js'));
	({ TopbarSidebarToggle } = await import('../../layout/topbar/TopbarSidebarToggle.jsx'));
	// The legacy store opens the sidebar on a first visit wider than 1023px, as jsdom's window is.
	if (bridge.readLegacyUiLayout().sidebarVisible) bridge.toggleLegacySidebar();
});

afterEach(() => {
	// Put the shared legacy singletons back in the state the next test expects.
	if (bridge.readLegacyUiLayout().sidebarVisible) bridge.toggleLegacySidebar();
	if (bridge.readLegacyUiLayout().themeMode !== 'light') bridge.toggleLegacyThemeMode();
	delete window.CinemataAnalytics;
});

// Each sidebar toggle starts LayoutStore's body-class transition: a 20 ms timer, then a 220 ms one.
// Let the last one finish while the document still exists.
afterAll(() => new Promise((resolve) => setTimeout(resolve, 300)));

describe('uiLayoutStore', () => {
	it('starts from what the legacy stores hold', () => {
		expect(useUiLayoutStore.getState()).toMatchObject(bridge.readLegacyUiLayout());
		expect(useUiLayoutStore.getState().themeMode).toBe('light');
	});

	it('opens and closes the sidebar through the legacy layout store', () => {
		act(() => useUiLayoutStore.getState().toggleSidebar());

		expect(useUiLayoutStore.getState().sidebarVisible).toBe(true);
		expect(bridge.readLegacyUiLayout().sidebarVisible).toBe(true);

		act(() => useUiLayoutStore.getState().toggleSidebar());

		expect(useUiLayoutStore.getState().sidebarVisible).toBe(false);
		expect(bridge.readLegacyUiLayout().sidebarVisible).toBe(false);
	});

	it('follows a sidebar toggle that a legacy page dispatches', () => {
		act(() => bridge.toggleLegacySidebar());

		expect(useUiLayoutStore.getState().sidebarVisible).toBe(true);
	});

	it('switches between light and dark mode and applies the dark class to the page', () => {
		act(() => useUiLayoutStore.getState().toggleThemeMode());

		expect(useUiLayoutStore.getState().themeMode).toBe('dark');
		expect(bridge.readLegacyUiLayout().themeMode).toBe('dark');
		expect(document.documentElement).toHaveClass('dark');

		act(() => useUiLayoutStore.getState().toggleThemeMode());

		expect(useUiLayoutStore.getState().themeMode).toBe('light');
		expect(document.documentElement).not.toHaveClass('dark');
	});

	it('follows a theme toggle that a legacy page dispatches', () => {
		act(() => bridge.toggleLegacyThemeMode());

		expect(useUiLayoutStore.getState().themeMode).toBe('dark');
	});
});

describe('legacyUiLayoutBridge', () => {
	it('stops reporting legacy changes once unsubscribed', () => {
		const onChange = vi.fn();
		const unsubscribe = bridge.subscribeLegacyUiLayout(onChange);

		act(() => bridge.toggleLegacySidebar());
		act(() => bridge.toggleLegacyThemeMode());
		expect(onChange).toHaveBeenCalledTimes(2);

		unsubscribe();
		act(() => bridge.toggleLegacySidebar());
		expect(onChange).toHaveBeenCalledTimes(2);
	});
});

describe('layout hooks', () => {
	it('useSidebarVisible re-renders when the sidebar opens', () => {
		const { result } = renderHook(() => useSidebarVisible());
		expect(result.current).toBe(false);

		act(() => bridge.toggleLegacySidebar());

		expect(result.current).toBe(true);
	});

	it('useThemeLogo gives the desktop logo by default and the mobile logo on request', () => {
		expect(renderHook(() => useThemeLogo()).result.current).toBe('/static/images/logo-desktop.png');
		expect(renderHook(() => useThemeLogo('mobile')).result.current).toBe('/static/images/logo-mobile.png');
	});

	it('useThemeSwitcher toggles the mode and records one theme_change event', () => {
		window.CinemataAnalytics = { track: vi.fn() };
		const { result } = renderHook(() => useThemeSwitcher());
		expect(result.current[0]).toBe('light');

		act(() => result.current[1]());

		expect(result.current[0]).toBe('dark');
		expect(window.CinemataAnalytics.track).toHaveBeenCalledTimes(1);
		expect(window.CinemataAnalytics.track).toHaveBeenCalledWith('theme_change');
	});

	it('the topbar menu button opens and closes the sidebar', () => {
		render(<TopbarSidebarToggle />);
		const button = screen.getByRole('button', { name: 'Open menu' });
		expect(button).toHaveAttribute('aria-expanded', 'false');

		fireEvent.click(button);

		expect(screen.getByRole('button', { name: 'Close menu' })).toHaveAttribute('aria-expanded', 'true');
		expect(bridge.readLegacyUiLayout().sidebarVisible).toBe(true);

		fireEvent.click(screen.getByRole('button', { name: 'Close menu' }));

		expect(screen.getByRole('button', { name: 'Open menu' })).toHaveAttribute('aria-expanded', 'false');
	});
});
