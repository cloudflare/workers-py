from django.db.backends.base.creation import BaseDatabaseCreation


class CFDatabaseCreation(BaseDatabaseCreation):
    """Tests run inside the bound database itself: a binding cannot create or drop databases."""

    def _get_test_db_name(self):
        return self.connection.settings_dict["NAME"]

    def _create_test_db(self, verbosity, autoclobber, keepdb=False):
        return self._get_test_db_name()

    def _destroy_test_db(self, test_database_name, verbosity):
        pass

    def test_db_signature(self):
        settings_dict = self.connection.settings_dict
        return (
            settings_dict["ENGINE"],
            settings_dict.get("CLOUDFLARE_BINDING"),
            self.connection.alias,
        )
