// The client boundary for the shop-operations tests (M9 / WP-C9): every NETWORK function of
// api/shopOperations.ts replaced by a vi.fn(), everything else (the error class, constants, pure helpers)
// left real. Used from a vi.mock factory, so this file must not import api/shopOperations itself:
//
//   vi.mock('<path>/api/shopOperations', async (importOriginal) => {
//     const { mockShopOpsApi } = await import('<path>/test-utils/shopOpsMock');
//     return mockShopOpsApi(await importOriginal());
//   });
//
// A call a test did not arrange rejects loudly, so a screen that asks the backend for something it should
// not have asked for (a member route on a customer page, a request the introspection did not allow) fails
// the test instead of passing on an undefined answer.
import { vi } from 'vitest';

export const SHOP_OPS_NETWORK_FUNCTIONS = [
  'opsRequest',
  'getBranch', 'updateBranchProfile', 'updateBranchLocation', 'updateShopSettings', 'replaceWeeklyHours',
  'putHoursException', 'deleteHoursException', 'getPublicHours',
  'getCatalogueCategories', 'listCatalogue', 'createCatalogueItem', 'getCatalogueItem', 'updateCatalogueItem',
  'publishCatalogueItem', 'withdrawCatalogueItem', 'addVariant', 'updateVariant', 'archiveVariant',
  'listPublicItems', 'getPublicItem',
  'listOffers', 'createOffer', 'updateOffer', 'endOffer',
  'getInventory', 'getLedger', 'adjustInventory', 'listTransfers', 'createTransfer',
  'listSuppliers', 'createSupplier', 'getSupplier', 'updateSupplier', 'putSupplierPrice', 'deleteSupplierPrice',
  'getBasket', 'listMyBaskets', 'setBasketItem', 'abandonBasket', 'checkoutBasket',
  'listShopBaskets', 'getShopBasket', 'setShopBasketItem',
  'listMyShopOrders', 'getMyShopOrder', 'cancelMyShopOrder', 'addMyShopOrderNote',
  'listShopOrders', 'getShopOrder', 'moveShopOrder', 'cancelShopOrder', 'addShopOrderNote',
] as const;

/** The member routes: stock, ledger, suppliers, the shop's orders and baskets, the private catalogue. A
 *  customer page must call none of them. */
export const SHOP_OPS_MEMBER_FUNCTIONS = [
  'getBranch', 'updateBranchProfile', 'updateBranchLocation', 'updateShopSettings', 'replaceWeeklyHours',
  'putHoursException', 'deleteHoursException',
  'listCatalogue', 'createCatalogueItem', 'getCatalogueItem', 'updateCatalogueItem', 'publishCatalogueItem',
  'withdrawCatalogueItem', 'addVariant', 'updateVariant', 'archiveVariant',
  'listOffers', 'createOffer', 'updateOffer', 'endOffer',
  'getInventory', 'getLedger', 'adjustInventory', 'listTransfers', 'createTransfer',
  'listSuppliers', 'createSupplier', 'getSupplier', 'updateSupplier', 'putSupplierPrice', 'deleteSupplierPrice',
  'listShopBaskets', 'getShopBasket', 'setShopBasketItem',
  'listShopOrders', 'getShopOrder', 'moveShopOrder', 'cancelShopOrder', 'addShopOrderNote',
] as const;

export function mockShopOpsApi<T extends object>(actual: T): T {
  const mocked: Record<string, unknown> = { ...(actual as Record<string, unknown>) };
  for (const name of SHOP_OPS_NETWORK_FUNCTIONS) {
    mocked[name] = vi.fn(() => Promise.reject(new Error(`unexpected call: ${name}`)));
  }
  return mocked as T;
}
