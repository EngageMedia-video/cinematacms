import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import UserContext from '../../../static/js/contexts/UserContext';
import { Topbar } from './Topbar';

vi.mock('../../../static/js/contexts/UserContext', async () => {
	const ReactModule = await import('react');
	return { default: ReactModule.createContext(null) };
});

vi.mock('../../shared/stores/legacyUiLayoutBridge.js', () => ({
	readLegacyUiLayout: () => ({ sidebarVisible: false, themeMode: 'light', logoDesktop: null, logoMobile: null }),
	subscribeLegacyUiLayout: () => () => {},
	toggleLegacySidebar: vi.fn(),
	toggleLegacyThemeMode: vi.fn(),
}));

vi.mock('./TopbarSidebarToggle', () => ({ TopbarSidebarToggle: () => null }));
vi.mock('./TopbarLogo', () => ({ TopbarLogo: () => null }));
vi.mock('./TopbarSearchDesktop', () => ({ TopbarSearchDesktop: () => null }));
vi.mock('./TopbarSearchMobileOverlay', () => ({ TopbarSearchMobileOverlay: () => null }));
vi.mock('./TopbarUploadButton', () => ({ TopbarUploadButton: () => null }));
vi.mock('./TopbarNotificationButton', () => ({ TopbarNotificationButton: () => null }));
vi.mock('./TopbarUserMenu', () => ({ TopbarUserMenu: () => null }));
vi.mock('./TopbarMobileBar', () => ({ TopbarMobileBar: () => null }));

function donateLinks(user) {
	render(
		<UserContext.Provider value={user}>
			<Topbar />
		</UserContext.Provider>
	);
	return within(screen.getByRole('banner')).getAllByRole('link', { name: 'DONATE' });
}

function hasIcon(link) {
	return link.querySelector('svg') !== null;
}

describe('Topbar', () => {
	it('gives an anonymous visitor the desktop DONATE and a compact mobile DONATE beside sign in', () => {
		const links = donateLinks({ is: { anonymous: true } });

		expect(links.map(hasIcon)).toEqual([true, false]);
		for (const link of links) expect(link).toHaveAttribute('data-analytics-action', 'donate_click');
	});

	it('shows a signed-in member only the desktop DONATE in the first row', () => {
		const links = donateLinks({ is: { anonymous: false }, can: { addMedia: true } });

		expect(links.map(hasIcon)).toEqual([true]);
	});

	it('gives the signed-in desktop DONATE a tooltip for its icon-only tablet width', () => {
		const [link] = donateLinks({ is: { anonymous: false }, can: { addMedia: true } });

		expect(link).toHaveAttribute('title', 'Donate');
	});

	it('keeps the full DONATE label without a tooltip for an anonymous visitor', () => {
		const [desktopLink] = donateLinks({ is: { anonymous: true } });

		expect(desktopLink).not.toHaveAttribute('title');
	});
});
