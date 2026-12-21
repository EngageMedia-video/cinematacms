import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useDebouncedValue } from './useDebouncedValue';

describe('useDebouncedValue', () => {
	beforeEach(() => {
		vi.useFakeTimers();
	});

	afterEach(() => {
		vi.useRealTimers();
	});

	it('passes a value on only after it has stayed the same for the delay', () => {
		const { result, rerender } = renderHook(({ value }) => useDebouncedValue(value, 300), {
			initialProps: { value: 'a' },
		});

		rerender({ value: 'ab' });
		act(() => vi.advanceTimersByTime(299));
		expect(result.current).toBe('a');

		act(() => vi.advanceTimersByTime(1));
		expect(result.current).toBe('ab');
	});

	it('collapses quick changes into the last one', () => {
		const { result, rerender } = renderHook(({ value }) => useDebouncedValue(value), {
			initialProps: { value: '' },
		});

		for (const value of ['d', 'do', 'doc']) {
			rerender({ value });
			act(() => vi.advanceTimersByTime(200));
		}
		expect(result.current).toBe('');

		act(() => vi.advanceTimersByTime(100));
		expect(result.current).toBe('doc');
	});
});
