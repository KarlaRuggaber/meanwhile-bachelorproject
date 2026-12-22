/** The study VPN's names for a person's phone (gateway-vpn/add-phone.sh): the dataset carries the id, so the portal
 *  fills in the source and the phone with the first data (process/Registration.md 3.2). */
export const vpnNames = (id: string) => ({ dataset: `gw_${id}_a`, device: `${id}_phone_vpn` });
