from odoo import Command, _, api, fields, models


class HotelBreakfastConsumption(models.Model):
    """Daily breakfast entitlement and consumption tracking per reservation and guest."""

    _name = "hotel.breakfast.consumption"
    _description = "Hotel Breakfast Consumption"
    _order = "date desc, id desc"
    _inherit = ["mail.thread"]

    name = fields.Char(string="Reference", compute="_compute_name", store=True)
    reservation_id = fields.Many2one(
        comodel_name="hotel.reservation",
        string="Reservation",
        required=True,
        ondelete="cascade",
        index=True,
    )
    guest_id = fields.Many2one(
        comodel_name="res.partner",
        string="Guest",
        index=True,
        help="Specific guest entitled to breakfast.",
    )
    guest_name = fields.Char(
        string="Guest Name",
        help="Name of the guest if individual partner record is not created.",
    )
    room_id = fields.Many2one(
        comodel_name="hotel.room",
        string="Room",
        related="reservation_id.room_id",
        store=True,
        index=True,
    )
    date = fields.Date(
        string="Breakfast Date",
        required=True,
        index=True,
        help="Date for which the breakfast is entitled/served.",
    )
    day_number = fields.Integer(
        string="Stay Day",
        help="Sequential day number of the stay (e.g. Day 1, Day 2...).",
    )
    is_entitled = fields.Boolean(
        string="Entitled",
        default=True,
        help="Whether this breakfast was included/purchased in the stay.",
    )
    state = fields.Selection(
        selection=[
            ("not_used", "Not Used"),
            ("used", "Used"),
        ],
        string="Status",
        default="not_used",
        required=True,
        tracking=True,
        index=True,
        help="Whether the entitled breakfast has been consumed.",
    )
    quantity = fields.Float(
        string="Quantity",
        default=1.0,
        digits="Product Unit",
    )
    user_id = fields.Many2one(
        comodel_name="res.users",
        string="Recorded By",
        readonly=True,
        copy=False,
        help="User who marked the breakfast as consumed or not used.",
    )
    recorded_at = fields.Datetime(
        string="Recorded At",
        readonly=True,
        copy=False,
        help="Timestamp when the consumption status was updated.",
    )
    notes = fields.Text(string="Notes")
    company_id = fields.Many2one(
        comodel_name="res.company",
        string="Company",
        related="reservation_id.company_id",
        store=True,
        index=True,
    )
    currency_id = fields.Many2one(
        comodel_name="res.currency",
        related="reservation_id.currency_id",
        string="Currency",
    )
    pos_order_id = fields.Many2one(
        comodel_name="pos.order",
        string="POS Order",
        readonly=True,
        copy=False,
        help="Point of Sale / Kitchen order generated when this breakfast was marked as used.",
    )

    @api.depends("reservation_id.name", "date", "guest_name", "guest_id.name")
    def _compute_name(self):
        for rec in self:
            gname = rec.guest_name or (rec.guest_id.name if rec.guest_id else _("Guest"))
            res_ref = rec.reservation_id.name or _("New")
            date_str = fields.Date.to_string(rec.date) if rec.date else ""
            rec.name = f"{res_ref} - {date_str} - {gname}"

    def action_mark_used(self):
        """Mark breakfast as consumed by the guest and send to POS / Kitchen."""
        self.write(
            {
                "state": "used",
                "user_id": self.env.user.id,
                "recorded_at": fields.Datetime.now(),
            }
        )
        for rec in self:
            pos_note = ""
            if not rec.pos_order_id:
                pos_order = rec._create_breakfast_pos_order()
                if pos_order:
                    rec.pos_order_id = pos_order.id
                    pos_note = _(" POS Order: %s.") % (pos_order.pos_reference or pos_order.name)
            rec.message_post(
                body=_(
                    "Breakfast on %(date)s marked as Used by %(user)s.%(pos_note)s",
                    date=rec.date,
                    user=self.env.user.name,
                    pos_note=pos_note,
                )
            )

    def _get_breakfast_pos_product(self):
        """Return a POS-enabled product for included breakfast orders."""
        company = self.company_id or self.env.company
        Product = self.env["product.product"].with_company(company)
        product = Product.search(
            [
                ("name", "ilike", "breakfast"),
                ("available_in_pos", "=", True),
                "|",
                ("company_id", "=", False),
                ("company_id", "=", company.id),
            ],
            limit=1,
        )
        if not product:
            product = Product.create(
                {
                    "name": "Hotel Breakfast (Included)",
                    "type": "service",
                    "available_in_pos": True,
                    "list_price": 0.0,
                    "sale_ok": True,
                    "purchase_ok": False,
                    "company_id": False,
                }
            )
        return product

    def _create_breakfast_pos_order(self):
        """Create a 0-amount POS order so the breakfast appears in POS and Kitchen."""
        self.ensure_one()
        company = self.company_id or self.env.company
        config = self.env["hotel.config"].with_company(company)._hotel_pos_room_service_config(company=company)
        if not config:
            config = self.env["pos.config"].search(
                [("company_id", "=", company.id)], limit=1
            )
        if not config:
            return False

        room_service = self.env["hotel.room.service.order"].with_company(company)
        session = room_service._open_session(config)
        method = room_service._room_charge_payment_method()
        room_service._ensure_payment_method_on_config(config, method)

        product = self._get_breakfast_pos_product()
        qty = self.quantity or 1
        guest_label = self.guest_name or (self.guest_id.name if self.guest_id else _("Guest"))
        room_num = self.room_id.number if self.room_id else ""
        note = _(
            "Included Breakfast - %(res)s (Room %(room)s) - %(guest)s - %(date)s",
            res=self.reservation_id.name or "",
            room=room_num,
            guest=guest_label,
            date=fields.Date.to_string(self.date) if self.date else "",
        )
        vals = {
            "session_id": session.id,
            "config_id": config.id,
            "partner_id": self.guest_id.id or False,
            "date_order": fields.Datetime.now(),
            "floating_order_name": _(
                "Breakfast: Room %(room)s - %(guest)s",
                room=room_num,
                guest=guest_label,
            ),
            "lines": [
                Command.create(
                    {
                        "name": product.display_name,
                        "full_product_name": product.display_name,
                        "product_id": product.id,
                        "qty": qty,
                        "price_unit": 0.0,
                        "discount": 0.0,
                        "price_type": "original",
                        "tax_ids": [Command.set([])],
                        "price_subtotal": 0.0,
                        "price_subtotal_incl": 0.0,
                        "customer_note": note,
                    }
                )
            ],
            "payment_ids": [
                Command.create(
                    {
                        "name": method.name,
                        "payment_method_id": method.id,
                        "amount": 0.0,
                        "payment_date": fields.Datetime.now(),
                    }
                )
            ],
            "amount_tax": 0.0,
            "amount_total": 0.0,
            "amount_paid": 0.0,
            "amount_return": 0.0,
            "amount_difference": 0.0,
        }
        if "general_note" in self.env["pos.order"]._fields:
            vals["general_note"] = note
        elif "internal_note" in self.env["pos.order"]._fields:
            vals["internal_note"] = note
        pos_order = self.env["pos.order"].create(vals)
        pos_order.action_pos_order_paid()
        return pos_order

    def action_open_pos_order(self):
        self.ensure_one()
        if not self.pos_order_id:
            return False
        return {
            "name": _("POS Order"),
            "type": "ir.actions.act_window",
            "res_model": "pos.order",
            "view_mode": "form",
            "res_id": self.pos_order_id.id,
        }

    def _register_hook(self):
        super()._register_hook()
        try:
            with self.env.cr.savepoint():
                self.env.cr.execute(
                    """
                    ALTER TABLE hotel_breakfast_consumption
                    ADD COLUMN IF NOT EXISTS pos_order_id integer;
                    """
                )
        except Exception:
            pass

    def action_mark_not_used(self):
        """Reset breakfast status back to not used."""
        self.write(
            {
                "state": "not_used",
                "user_id": self.env.user.id,
                "recorded_at": fields.Datetime.now(),
            }
        )
        for rec in self:
            rec.message_post(
                body=_(
                    "Breakfast on %(date)s marked as Not Used by %(user)s.",
                    date=rec.date,
                    user=self.env.user.name,
                )
            )
