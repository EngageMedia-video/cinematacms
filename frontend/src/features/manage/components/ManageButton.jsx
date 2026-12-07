import { Button } from '../../shared/components';
import { cn } from '../../shared/utils/classNames';

/**
 * The design-system Button as the manage pages draw it. The manage-page design keeps
 * labels as written, in sentence case at medium weight, where the site's Button
 * uppercases them in bold, and gives every button 36px, or a 44px target on a phone.
 */
export function ManageButton({ className, ...props }) {
	return (
		<Button
			className={cn('min-h-9 normal-case font-medium max-sm:min-h-11 max-sm:min-w-11', className)}
			{...props}
		/>
	);
}
