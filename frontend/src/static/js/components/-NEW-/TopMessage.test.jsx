import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import TopMessage from './TopMessage';

const MESSAGE =
	'<strong>Maintenance</strong> tonight. <a href="https://cinemata.org/status">Status</a>' +
	'<img src=x onerror=alert(1)><script>alert(1)</script>';

describe('TopMessage', () => {
	it('strips script elements from the message', () => {
		const { container } = render(<TopMessage message={MESSAGE} onClick={() => {}} />);

		expect(container.querySelector('script')).toBeNull();
	});

	it('strips event-handler attributes from the message', () => {
		const { container } = render(<TopMessage message={MESSAGE} onClick={() => {}} />);

		expect(container.querySelector('[onerror]')).toBeNull();
	});

	it('keeps safe formatting and links in the message', () => {
		const { container } = render(<TopMessage message={MESSAGE} onClick={() => {}} />);

		expect(container.querySelector('.top-message--text strong')).toHaveTextContent('Maintenance');
		expect(container.querySelector('.top-message--text a')).toHaveAttribute('href', 'https://cinemata.org/status');
	});
});
