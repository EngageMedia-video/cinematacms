import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { MediaListHeader } from './MediaListHeader';

const DESC =
	'<strong>Curated</strong> by <a href="https://cinemata.org/members/jen">Jen</a>' +
	'<img src=x onerror=alert(1)><script>alert(1)</script>';

describe('MediaListHeader', () => {
	it('strips script elements from the description', () => {
		const { container } = render(<MediaListHeader title="Latest" desc={DESC} />);

		expect(container.querySelector('script')).toBeNull();
	});

	it('strips event-handler attributes from the description', () => {
		const { container } = render(<MediaListHeader title="Latest" desc={DESC} />);

		expect(container.querySelector('[onerror]')).toBeNull();
	});

	it('keeps safe formatting and links in the description', () => {
		const { container } = render(<MediaListHeader title="Latest" desc={DESC} />);

		expect(container.querySelector('.hw-category-description strong')).toHaveTextContent('Curated');
		expect(container.querySelector('.hw-category-description a')).toHaveAttribute(
			'href',
			'https://cinemata.org/members/jen'
		);
	});
});
