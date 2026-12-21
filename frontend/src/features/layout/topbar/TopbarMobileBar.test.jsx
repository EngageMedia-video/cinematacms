import React from 'react';
import { render, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import UserContext from '../../../static/js/contexts/UserContext';
import { TopbarMobileBar } from './TopbarMobileBar';

const layout = vi.hoisted(() => ({ sidebarOpen: false }));

vi.mock('../../../static/js/contexts/UserContext', async () => {
	const ReactModule = await import('react');
	return { default: ReactModule.createContext(null) };
});

vi.mock('../../../static/js/contexts/LinksContext', async () => {
	const ReactModule = await import('react');
	return { default: ReactModule.createContext({ user: { addMedia: '/upload' } }) };
});

vi.mock('../../../static/js/stores/LayoutStore.js', () => ({
	default: { get: () => layout.sidebarOpen, on: vi.fn(), removeListener: vi.fn() },
}));

const uploader = { is: { anonymous: false }, can: { addMedia: true } };
const visitor = { is: { anonymous: true }, can: { login: true } };

function renderAt(path, user, { sidebarOpen = false } = {}) {
	layout.sidebarOpen = sidebarOpen;
	window.history.pushState({}, '', path);
	const { container } = render(
		<UserContext.Provider value={user}>
			<TopbarMobileBar />
		</UserContext.Provider>
	);
	return within(container);
}

afterEach(() => {
	layout.sidebarOpen = false;
	window.history.pushState({}, '', '/');
});

describe('TopbarMobileBar', () => {
	it('puts DONATE beside UPLOAD MEDIA for a signed-in uploader on the home page', () => {
		const row = renderAt('/', uploader);

		expect(row.getByRole('link', { name: 'DONATE' })).toHaveAttribute('href', 'https://support.cinemata.org');
		expect(row.getByRole('link', { name: 'Upload media' })).toBeInTheDocument();
	});

	it('keeps an inner page row to back, title and upload so the title stays readable', () => {
		const row = renderAt('/latest', uploader);

		expect(row.getByRole('button', { name: 'Go back' })).toBeInTheDocument();
		expect(row.getByRole('heading', { name: 'Recent uploads' })).toBeInTheDocument();
		expect(row.getByRole('link', { name: 'Upload media' })).toBeInTheDocument();
		expect(row.queryByRole('link', { name: 'DONATE' })).toBeNull();
	});

	it('shows DONATE on an inner page once the signed-in member opens the menu', () => {
		const row = renderAt('/latest', uploader, { sidebarOpen: true });

		expect(row.getByRole('link', { name: 'DONATE' })).toBeInTheDocument();
		expect(row.getByRole('link', { name: 'Upload media' })).toBeInTheDocument();
	});

	it('shows DONATE to a signed-in member who cannot upload', () => {
		const row = renderAt('/', { is: { anonymous: false }, can: { addMedia: false } });

		expect(row.getByRole('link', { name: 'DONATE' })).toBeInTheDocument();
		expect(row.queryByRole('link', { name: 'Upload media' })).toBeNull();
	});

	it.each(['/', '/latest'])('leaves DONATE to the first row for an anonymous visitor on %s', (path) => {
		const row = renderAt(path, visitor);

		expect(row.queryByRole('link', { name: 'DONATE' })).toBeNull();
	});
});
