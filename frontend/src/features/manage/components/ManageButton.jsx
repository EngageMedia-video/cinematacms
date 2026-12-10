import { Button } from '../../shared/components';
import { cn } from '../../shared/utils/classNames';

/**
 * The design-system Button at the manage pages' size: its uppercase bold label and
 * variants as the other Cinemata pages use them, 36px tall, or a 44px target on a phone.
 */
export function ManageButton({ className, ...props }) {
	return <Button className={cn('min-h-9 max-sm:min-h-11 max-sm:min-w-11', className)} {...props} />;
}
